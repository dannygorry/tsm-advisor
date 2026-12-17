"""Buy / post / hold / skip calls, logged when made and scored when due.

Each call combines independent signals (price trend, supply, region demand,
price vs baseline, event rules), states a confidence with a probability, and
keeps the evidence. Calls are written to `prediction` before they are shown,
with their numbers frozen, so `score` can judge them honestly later.

Strategies
  flip       quick day flip: price well under its baseline, sells well -> buy now, relist in 1-2 days
  stockpile  buy ahead of demand (event build-up or a steady rise) and sell at the peak
  sell       post now: event demand peaking, or price well above baseline
  avoid      falling or flooding market, or data too thin or suspicious to trust

Gold only. Nothing here is real-money advice.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
import time
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import events, items, store, trends
from .appdata import normalize_item
from .characters import Roster
from .money import gold

AH_CUT = 0.05
HIT_MOVE = 0.10
FLIP_DISCOUNT = 0.70        # price at or under 70% of baseline
MIN_FLIP_SALE_RATE = 0.20   # region sale rate needed to call a flip
MIN_FLIP_SOLD_PER_DAY = 2.0  # region sales a day needed to call a flip
PROBABILITY = {"low": 0.55, "medium": 0.70, "high": 0.85}

SCHEMA = """
CREATE TABLE IF NOT EXISTS prediction (
    id INTEGER PRIMARY KEY,
    made_at INTEGER NOT NULL,
    item TEXT NOT NULL,
    realm TEXT NOT NULL,
    action TEXT NOT NULL,
    strategy TEXT NOT NULL,
    direction TEXT NOT NULL,
    horizon_days INTEGER NOT NULL,
    entry_price INTEGER,
    target_price INTEGER,
    confidence TEXT NOT NULL,
    probability REAL NOT NULL,
    evidence_json TEXT NOT NULL,
    event_id INTEGER,
    rule TEXT
);
CREATE INDEX IF NOT EXISTS prediction_item ON prediction (item, made_at);
CREATE TABLE IF NOT EXISTS prediction_score (
    prediction_id INTEGER PRIMARY KEY REFERENCES prediction(id),
    scored_at INTEGER NOT NULL,
    exit_price INTEGER,
    exit_day TEXT,
    move_pct REAL,
    return_pct REAL,
    hit INTEGER NOT NULL,
    brier REAL NOT NULL
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    items.ensure_schema(conn)
    events.ensure_schema(conn)


@dataclass
class Call:
    item: str
    realm: str
    action: str          # buy, post, hold, skip
    strategy: str        # flip, stockpile, sell, avoid, none
    direction: str       # up, down, flat
    horizon_days: int
    entry_price: int | None
    target_price: int | None
    confidence: str
    probability: float
    evidence: list[dict] = field(default_factory=list)
    flags: list[dict] = field(default_factory=list)
    category: str | None = None
    name: str | None = None
    event_id: int | None = None
    rule: str | None = None
    max_spend: int | None = None
    sold_per_day: float | None = None
    sale_rate: float | None = None
    id: int | None = None

    def as_dict(self) -> dict:
        return dict(self.__dict__)

    @property
    def expected_return_pct(self) -> float | None:
        if not self.entry_price or not self.target_price:
            return None
        if self.direction == "up":
            return round((self.target_price * (1 - AH_CUT) - self.entry_price) / self.entry_price * 100, 1)
        return None


# ---------------------------------------------------------------- signals -> call

def _baseline_values(report: trends.ItemReport) -> list[int]:
    """Only 14-day values: TSM realm market value and region market value.

    TSM's historical values are 60-day averages and region sale average has no stated window,
    so they are shown for reference but never drive a call.
    """
    vals = [(report.latest or {}).get("market_value"), report.baseline.get("region_market_value")]
    return [int(v) for v in vals if v]


def _baseline(report: trends.ItemReport) -> int | None:
    """Median of the 14-day values."""
    vals = _baseline_values(report)
    return int(statistics.median(vals)) if vals else None


def _flip_target(report: trends.ItemReport) -> int | None:
    """Conservative resale price: the lowest of the baseline values."""
    vals = _baseline_values(report)
    return min(vals) if vals else None


def _confidence(n_agree: int, flag_names: set[str], has_event: bool, has_trend: bool, has_supply: bool,
                priced_days: int) -> str:
    if n_agree <= 1 or flag_names & {"thin", "young_history", "suspicious"}:
        return "low"
    if has_event and has_trend and has_supply and priced_days >= trends.LOOKBACK_DAYS and not flag_names:
        return "high"
    if n_agree >= 2 and "stale" not in flag_names:
        return "medium"
    return "low"


def build_call(conn: sqlite3.Connection, item, *, realm: str | None = None, now: int | None = None,
               impacts: list[dict] | None = None, roster: Roster | None = None,
               rules: dict | None = None) -> Call:
    """Combine every signal for one item into one call with evidence."""
    now = int(now if now is not None else time.time())
    rules = rules or events.load_rules()
    today = (store._EPOCH + timedelta(seconds=now)).date()
    impacts = impacts if impacts is not None else events.impacts(conn, today=today, rules=rules)
    roster = roster or Roster.load()
    report = trends.item_report(conn, item, realm=realm, now=now)
    item = report.item
    cached = items.get(conn, item) or {}
    category = items.category_of(conn, item, rules.get("item_overrides"))
    flags = report.flags
    flag_names = report.flag_names()
    latest = report.latest or {}
    price = latest.get("min_buyout")
    listings = latest.get("num_auctions")
    baseline = _baseline(report)
    max_hold = int(roster.profile.get("max_hold_days") or 14)

    up, down, evidence = [], [], []

    def vote(direction: str, signal: str, text: str, **data):
        (up if direction == "up" else down).append(signal)
        evidence.append({"signal": signal, "direction": direction, "text": text, **data})

    # 1. price trend (28-day preferred, 7-day as early read)
    trend = report.trend_long or report.trend_7d
    if trend and trend["direction"] != "flat":
        vote("up" if trend["direction"] == "rising" else "down", "trend",
             f"{trend['window_days']}-day trend {trend['pct_per_week']:+.1f}%/week over {trend['days_used']} days",
             pct_per_week=trend["pct_per_week"])
    # 2. supply
    supply = report.supply
    if supply and supply["state"] == "crash":
        vote("up", "supply", f"supply crash: {supply['listings_today']:g} listed vs {supply['listings_14d_median']:g} "
                             f"usual, price holding", ratio=supply["listings_ratio"])
    elif supply and supply["state"] == "flood":
        vote("down", "supply", f"supply flood: {supply['listings_today']:g} listed vs {supply['listings_14d_median']:g} "
                               f"usual, price slipping", ratio=supply["listings_ratio"])
    # 3. region demand
    demand = report.demand
    if demand and demand["state"] != "flat":
        vote("up" if demand["state"] == "rising" else "down", "demand",
             f"region sold/day {demand['change_pct']:+.0f}% (7-day vs {trends.LOOKBACK_DAYS}-day)", change_pct=demand["change_pct"])
    # 4. price vs baseline
    discount = None
    if price and baseline:
        discount = price / baseline
        if discount <= FLIP_DISCOUNT:
            vote("up", "value", f"lowest price is {discount:.0%} of baseline {gold(baseline)}", ratio=round(discount, 2))
        elif discount >= 1.3:
            vote("down", "value", f"lowest price is {discount:.0%} of baseline {gold(baseline)}", ratio=round(discount, 2))
    # 5. events
    event_hit = None
    if category:
        matching = [i for i in impacts if category in i["categories"]]
        active = [i for i in matching if i["phase"] != "upcoming"]
        if active:
            event_hit = max(active, key=lambda i: i["weight"])
        elif matching:
            event_hit = min(matching, key=lambda i: i["days_until"])
        if event_hit and event_hit["phase"] == "upcoming" and event_hit["days_until"] > max_hold + 3:
            buy_from = today + timedelta(days=event_hit["days_until"] - max_hold)
            evidence.append({"signal": "event", "direction": "info", "event_id": event_hit["event_id"],
                             "text": f"{event_hit['event']} on {event_hit['starts_on']} will raise {category} demand; "
                                     f"too far out for your {max_hold}-day hold, start stocking around {buy_from}"})
            event_hit = None
        if event_hit:
            if event_hit["phase"] in ("build_up", "upcoming"):
                vote("up", "event", f"{event_hit['event']} ({event_hit['starts_on']}, {event_hit['certainty']}): "
                                    f"rule {event_hit['tag']} raises {category} demand, {event_hit['phase']}",
                     event_id=event_hit["event_id"], weight=event_hit["weight"])
            elif event_hit["phase"] == "peak":
                evidence.append({"signal": "event", "direction": "sell",
                                 "text": f"{event_hit['event']}: {category} demand peaking now",
                                 "event_id": event_hit["event_id"]})
            elif event_hit["phase"] == "fading":
                vote("down", "event", f"{event_hit['event']}: {category} demand fading",
                     event_id=event_hit["event_id"])
    # 6. your professions (context, not a vote)
    mine = events.profession_categories(list(roster.active_professions()), rules)
    if category and category in mine:
        evidence.append({"signal": "profession", "direction": "info",
                         "text": f"your {', '.join(mine[category])} character(s) make, gather or use {category}"})

    has_event = any(e["signal"] == "event" for e in evidence if e["direction"] == "up")
    sale = trends.sale_rate(report.baseline.get("sale_pct"))

    # ---- decide
    action, strategy, direction, horizon, target = "hold", "none", "flat", 7, price
    event_peak = event_hit and event_hit["phase"] == "peak"
    if "suspicious" in flag_names or price is None:
        action, strategy = "skip", "avoid"
    elif event_peak or (discount and discount >= 1.3 and len(up) <= len(down) and "trend" not in down):
        action, strategy, direction, horizon = "post", "sell", "down", 7
        target = price
    elif len(up) > len(down) and up:
        stock = "event" in up or ("trend" in up and "value" not in up)
        if stock:
            strategy = "stockpile"
            if event_hit and event_hit["days_until"] > 0:
                horizon = event_hit["days_until"] + 3   # sell into the first days of the event
            else:
                horizon = 14
            horizon = min(horizon, max_hold)
            gain = max(0.15, (trend or {}).get("pct_per_week", 0) / 100 * horizon / 7)
            target = int(max(baseline or 0, price * (1 + gain)))
        else:
            strategy, horizon = "flip", 2
            target = _flip_target(report) or int(price * 1.3)
            recent = latest.get("market_value_recent")
            realm_mv = latest.get("market_value")
            if recent and price >= 0.9 * recent and baseline and recent < 0.8 * baseline:
                # The realm has been trading at this price lately: a drop, not one cheap listing.
                cap = realm_mv or int(recent * 1.15)
                if cap < target:
                    target = int(cap)
                evidence.append({"signal": "recent", "direction": "info",
                                 "text": f"realm has traded near {gold(recent)} recently (usual {gold(baseline)}): "
                                         f"a realm-wide drop, so relist target capped at {gold(target)}"})
        action, direction = "buy", "up"
        if strategy == "flip":
            sold = report.baseline.get("sold_per_day")
            slow = []
            if sold is None or sold < MIN_FLIP_SOLD_PER_DAY:
                slow.append(f"only {sold if sold is not None else '?'} sold a day region-wide")
            if sale is None or sale < MIN_FLIP_SALE_RATE:
                slow.append(f"sale rate {f'{sale:.0%}' if sale is not None else '?'}")
            if target is not None and target * (1 - AH_CUT) <= price * 1.10:
                slow.append("too little margin after the 5% AH cut")
            if slow:
                evidence.append({"signal": "liquidity", "direction": "info",
                                 "text": "not a quick flip: " + ", ".join(slow)})
                action, strategy, direction, target = "hold", "none", "flat", price
    elif len(down) > len(up) and down:
        action, strategy, direction = "skip", "avoid", "down"
        target = int(price * 0.9) if price else None

    agreeing = len([s for s in (up if direction == "up" else down) if not s.startswith("_")])
    confidence = _confidence(
        agreeing if direction != "flat" else 1, flag_names, has_event,
        "trend" in (up if direction == "up" else down), "supply" in (up if direction == "up" else down),
        (report.trend_long or {}).get("days_used", 0),
    )

    budget = roster.profile.get("gold_budget")
    max_spend = int(budget * 10000 * 0.10) if budget and action == "buy" else None

    return Call(
        item=item, realm=report.realm or "", action=action, strategy=strategy, direction=direction,
        horizon_days=int(horizon), entry_price=price, target_price=target, confidence=confidence,
        probability=PROBABILITY[confidence], evidence=evidence, flags=flags, category=category,
        name=cached.get("name"), event_id=(event_hit or {}).get("event_id"),
        rule=(event_hit or {}).get("tag"), max_spend=max_spend,
        sold_per_day=report.baseline.get("sold_per_day"), sale_rate=sale,
    )


# ---------------------------------------------------------------- logging

def log_call(conn: sqlite3.Connection, call: Call, now: int | None = None) -> int:
    """Freeze a call. A repeat of the same open call within 24 hours is not logged twice."""
    ensure_schema(conn)
    now = int(now if now is not None else time.time())
    row = conn.execute(
        """SELECT p.id FROM prediction p LEFT JOIN prediction_score s ON s.prediction_id = p.id
           WHERE p.item = ? AND p.realm = ? AND p.action = ? AND p.strategy = ? AND p.made_at > ?
             AND s.prediction_id IS NULL ORDER BY p.made_at DESC LIMIT 1""",
        (call.item, call.realm, call.action, call.strategy, now - 86400),
    ).fetchone()
    if row:
        call.id = row["id"]
        return call.id
    evidence = {"evidence": call.evidence, "flags": call.flags, "category": call.category}
    cur = conn.execute(
        """INSERT INTO prediction (made_at, item, realm, action, strategy, direction, horizon_days, entry_price,
                                   target_price, confidence, probability, evidence_json, event_id, rule)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (now, call.item, call.realm, call.action, call.strategy, call.direction, call.horizon_days,
         call.entry_price, call.target_price, call.confidence, call.probability,
         json.dumps(evidence), call.event_id, call.rule),
    )
    conn.commit()
    call.id = cur.lastrowid
    return call.id


def candidates(conn: sqlite3.Connection, realm: str, now: int, min_price: int = 0) -> list[str]:
    since = store.day_of(now - 3 * 86400)
    return [r["item"] for r in conn.execute(
        """SELECT DISTINCT k.item FROM realm_daily d JOIN item_key k ON k.id = d.item_id
           WHERE d.realm = ? AND d.day >= ? AND COALESCE(d.median_price, 0) >= ?""",
        (realm, since, min_price),
    )]


def predict(conn: sqlite3.Connection, *, realm: str | None = None, now: int | None = None,
            min_price: int = 0, limit: int = 15, log: bool = True, roster: Roster | None = None,
            categories: set[str] | None = None, mine_only: bool = False) -> dict:
    """Scan the market and return the best flips, stockpiles and sells, logging each one shown."""
    ensure_schema(conn)
    now = int(now if now is not None else time.time())
    realm = realm or trends.default_realm(conn)
    out = {"realm": realm, "flip": [], "stockpile": [], "sell": []}
    if realm is None:
        return out
    rules = events.load_rules()
    roster = roster or Roster.load()
    today = (store._EPOCH + timedelta(seconds=now)).date()
    impacts = events.impacts(conn, today=today, rules=rules)
    mine = set(events.profession_categories(list(roster.active_professions()), rules))
    rank = {"high": 3, "medium": 2, "low": 1}
    for item in candidates(conn, realm, now, min_price):
        call = build_call(conn, item, realm=realm, now=now, impacts=impacts, roster=roster, rules=rules)
        if call.strategy not in out:
            continue
        if categories and call.category not in categories:
            continue
        if mine_only and call.category not in mine:
            continue
        out[call.strategy].append(call)
    def gold_per_day(c: Call) -> float:
        """Profit per unit after the AH cut times how many sell a day (capped): favours easy, liquid flips."""
        if not c.entry_price or not c.target_price:
            return 0.0
        sold = c.sold_per_day or 0
        return (c.target_price * (1 - AH_CUT) - c.entry_price) * min(sold, 20)

    for key in ("flip", "stockpile", "sell"):
        if key == "flip":
            out[key].sort(key=lambda c: (-rank[c.confidence], -gold_per_day(c)))
        else:
            out[key].sort(key=lambda c: (-rank[c.confidence], -(c.expected_return_pct or 0), -(c.entry_price or 0)))
        out[key] = out[key][:limit]
        if log:
            for call in out[key]:
                log_call(conn, call, now=now)
    return out


# ---------------------------------------------------------------- scoring

def _exit_price(conn: sqlite3.Connection, item: str, realm: str, day: str) -> tuple[int | None, str | None]:
    """Realm daily median on the horizon day, or the next day with data (up to 2 days later)."""
    iid = store.item_id(conn, item)
    if iid is None:
        return None, None
    end = (date.fromisoformat(day) + timedelta(days=2)).isoformat()
    row = conn.execute(
        """SELECT day, median_price FROM realm_daily WHERE realm = ? AND item_id = ? AND day >= ? AND day <= ?
             AND median_price IS NOT NULL ORDER BY day LIMIT 1""",
        (realm, iid, day, end),
    ).fetchone()
    return (row["median_price"], row["day"]) if row else (None, None)


def score_due(conn: sqlite3.Connection, now: int | None = None) -> dict:
    """Score every call whose horizon has passed and whose exit day has data."""
    ensure_schema(conn)
    now = int(now if now is not None else time.time())
    due = conn.execute(
        """SELECT p.* FROM prediction p LEFT JOIN prediction_score s ON s.prediction_id = p.id
           WHERE s.prediction_id IS NULL AND p.made_at + p.horizon_days * 86400 <= ?""",
        (now,),
    ).fetchall()
    scored, waiting, unscorable = 0, 0, 0
    for p in due:
        exit_day = store.day_of(p["made_at"] + p["horizon_days"] * 86400)
        exit_price, used_day = _exit_price(conn, p["item"], p["realm"], exit_day)
        entry = p["entry_price"]
        if exit_price is None or not entry:
            # Give up after a week past the horizon with no data.
            if now - (p["made_at"] + p["horizon_days"] * 86400) > 7 * 86400 or not entry:
                conn.execute("INSERT INTO prediction_score VALUES (?, ?, NULL, NULL, NULL, NULL, 0, ?)",
                             (p["id"], now, p["probability"] ** 2))
                unscorable += 1
            else:
                waiting += 1
            continue
        move = (exit_price - entry) / entry
        ret = (exit_price * (1 - AH_CUT) - entry) / entry if p["direction"] == "up" else None
        if p["direction"] == "up":
            hit = move >= HIT_MOVE
        elif p["direction"] == "down":
            hit = move <= -HIT_MOVE
        else:
            hit = abs(move) < HIT_MOVE
        brier = (p["probability"] - (1 if hit else 0)) ** 2
        conn.execute("INSERT INTO prediction_score VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (p["id"], now, exit_price, used_day, round(move * 100, 2),
                      round(ret * 100, 2) if ret is not None else None, int(hit), round(brier, 4)))
        scored += 1
    conn.commit()
    return {"scored": scored, "waiting_for_data": waiting, "unscorable": unscorable}


def scorecard(conn: sqlite3.Connection) -> dict:
    ensure_schema(conn)

    def group(expr: str) -> list[dict]:
        return [dict(r) for r in conn.execute(
            f"""SELECT {expr} AS key, COUNT(*) AS calls, ROUND(AVG(s.hit) * 100, 1) AS hit_rate,
                       ROUND(AVG(s.return_pct), 1) AS mean_return_pct, ROUND(AVG(s.brier), 3) AS brier,
                       ROUND(AVG(p.probability) * 100, 0) AS stated_pct
                FROM prediction p JOIN prediction_score s ON s.prediction_id = p.id
                WHERE s.exit_price IS NOT NULL GROUP BY key ORDER BY calls DESC"""
        )]

    open_calls = conn.execute(
        """SELECT COUNT(*) AS n FROM prediction p LEFT JOIN prediction_score s ON s.prediction_id = p.id
           WHERE s.prediction_id IS NULL"""
    ).fetchone()["n"]
    by_signal: dict[str, list[int]] = {}
    for r in conn.execute(
        """SELECT p.evidence_json, s.hit FROM prediction p JOIN prediction_score s ON s.prediction_id = p.id
           WHERE s.exit_price IS NOT NULL"""
    ):
        for e in json.loads(r["evidence_json"])["evidence"]:
            if e["direction"] in ("up", "down"):
                by_signal.setdefault(e["signal"], []).append(r["hit"])
    return {
        "open_calls": open_calls,
        "by_confidence": group("p.confidence"),
        "by_strategy": group("p.strategy"),
        "by_rule": group("COALESCE(p.rule, '(no event)')"),
        "by_signal": [{"key": k, "calls": len(v), "hit_rate": round(sum(v) / len(v) * 100, 1)}
                      for k, v in sorted(by_signal.items())],
        "warnings": _calibration_warnings(group("p.confidence")),
    }


def _calibration_warnings(rows: list[dict]) -> list[str]:
    rates = {r["key"]: r for r in rows if r["calls"] >= 10}
    warnings = []
    for lo, hi in (("low", "medium"), ("medium", "high")):
        if lo in rates and hi in rates and rates[hi]["hit_rate"] < rates[lo]["hit_rate"]:
            warnings.append(f"{hi} calls hit less often than {lo} calls: lower the weights behind {hi} calls")
    for k, r in rates.items():
        if r["hit_rate"] is not None and r["hit_rate"] + 15 < r["stated_pct"]:
            warnings.append(f"{k} calls hit {r['hit_rate']}% but claim {r['stated_pct']:.0f}%: overconfident")
    return warnings
