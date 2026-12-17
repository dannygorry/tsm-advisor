"""Trend signals and data-quality flags from the archived history.

Every signal uses robust statistics (medians, Theil-Sen slopes) so one bad
listing cannot move it. Each signal states the minimum history it needs and
reports `None` until that much exists.
"""

from __future__ import annotations

import math
import os
import sqlite3
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import store
from .appdata import normalize_item

TREND_FLAG_PCT_PER_WEEK = 10.0
CRASH_RATIO = 0.40
FLOOD_RATIO = 2.50
MIN_DAYS = {"trend": 7, "supply": 14, "cycle": 14, "volatility": 14, "demand": 7}
# Only the last LOOKBACK_DAYS of history are used (Daniel: older data misleads).
# Override with $TSM_ADVISOR_LOOKBACK_DAYS.
LOOKBACK_DAYS = int(os.environ.get("TSM_ADVISOR_LOOKBACK_DAYS") or 14)
STALE_REALM_HOURS = 6
STALE_REGION_HOURS = 36
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# ---------------------------------------------------------------- statistics

def theil_sen(xs: list[float], ys: list[float]) -> float | None:
    """Median of pairwise slopes: robust to outliers."""
    slopes = []
    n = len(xs)
    for i in range(n):
        for j in range(i + 1, n):
            dx = xs[j] - xs[i]
            if dx:
                slopes.append((ys[j] - ys[i]) / dx)
    return statistics.median(slopes) if slopes else None


def pct_per_week(log_slope_per_day: float) -> float:
    return (math.exp(log_slope_per_day * 7) - 1) * 100


def max_drawdown(prices: list[float]) -> float:
    """Largest fall from a running peak, as a percent."""
    peak, worst = None, 0.0
    for p in prices:
        peak = p if peak is None or p > peak else peak
        if peak:
            worst = max(worst, (peak - p) / peak * 100)
    return worst


def sale_rate(raw) -> float | None:
    """TSM's regionSalePercent as a 0-1 fraction. Values over 100 are read as hundredths of a percent.

    The exact scaling TSM uses has not been confirmed against a real file yet.
    """
    if raw is None:
        return None
    raw = float(raw)
    return raw / 10000 if raw > 100 else raw / 100


def _day_index(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() // 86400)


# ---------------------------------------------------------------- data access

def default_realm(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT realm, COUNT(*) AS n FROM snapshot WHERE target = 'realm_scan' GROUP BY realm ORDER BY n DESC LIMIT 1"
    ).fetchone()
    return row["realm"] if row else None


def daily_series(conn: sqlite3.Connection, item_id: int, realm: str, since_day: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT day, median_price, min_price, median_listings, min_listings, scans
           FROM realm_daily WHERE realm = ? AND item_id = ? AND day >= ? ORDER BY day""",
        (realm, item_id, since_day),
    )]


def region_series(conn: sqlite3.Connection, item_id: int, since: int) -> list[dict]:
    """Latest region values per UTC day."""
    by_day: dict[str, dict] = {}
    for r in conn.execute(
        """SELECT s.download_time, t.region_market_value, t.region_historical, t.region_sale,
                  t.sold_per_day, t.sale_pct
           FROM region_daily t JOIN snapshot s ON s.id = t.snapshot_id
           WHERE t.item_id = ? AND s.download_time >= ? ORDER BY s.download_time""",
        (item_id, since),
    ):
        entry = by_day.setdefault(store.day_of(r["download_time"]), {"day": store.day_of(r["download_time"])})
        for k in ("region_market_value", "region_historical", "region_sale", "sold_per_day", "sale_pct"):
            if r[k] is not None:
                entry[k] = r[k]
    return [by_day[d] for d in sorted(by_day)]


def latest_realm_hist(conn: sqlite3.Connection, item_id: int, realm: str) -> int | None:
    row = conn.execute(
        """SELECT t.historical FROM realm_hist t JOIN snapshot s ON s.id = t.snapshot_id
           WHERE t.item_id = ? AND s.realm = ? ORDER BY s.download_time DESC LIMIT 1""",
        (item_id, realm),
    ).fetchone()
    return row["historical"] if row else None


def latest_scan(conn: sqlite3.Connection, item_id: int, realm: str) -> dict | None:
    row = conn.execute(
        """SELECT s.download_time, r.min_buyout, r.num_auctions, r.market_value_recent, r.market_value
           FROM realm_scan r JOIN snapshot s ON s.id = r.snapshot_id
           WHERE r.item_id = ? AND s.realm = ? AND s.target = 'realm_scan' AND r.min_buyout IS NOT NULL
           ORDER BY s.download_time DESC LIMIT 1""",
        (item_id, realm),
    ).fetchone()
    return dict(row) if row else None


def last_sync(conn: sqlite3.Connection, target: str, realm: str | None = None) -> int | None:
    clause, params = ("AND realm = ?", [target, realm]) if realm else ("", [target])
    row = conn.execute(f"SELECT MAX(download_time) AS t FROM snapshot WHERE target = ? {clause}", params).fetchone()
    return row["t"]


# ---------------------------------------------------------------- signals

def price_trend(series: list[dict], window: int) -> dict | None:
    pts = [(s["day"], s["median_price"]) for s in series[-window:] if s.get("median_price")]
    if len(pts) < MIN_DAYS["trend"]:
        return None
    xs = [_day_index(d) for d, _ in pts]
    ys = [math.log(p) for _, p in pts]
    slope = theil_sen(xs, ys)
    if slope is None:
        return None
    weekly = pct_per_week(slope)
    direction = "rising" if weekly >= TREND_FLAG_PCT_PER_WEEK else "falling" if weekly <= -TREND_FLAG_PCT_PER_WEEK else "flat"
    return {"window_days": window, "days_used": len(pts), "pct_per_week": round(weekly, 1), "direction": direction}


def supply_signal(series: list[dict]) -> dict | None:
    window = [s for s in series[-14:] if s.get("median_listings") is not None and s.get("median_price")]
    if len(window) < MIN_DAYS["supply"]:
        return None
    med_listings = statistics.median(s["median_listings"] for s in window)
    med_price = statistics.median(s["median_price"] for s in window)
    today = window[-1]
    ratio = today["median_listings"] / med_listings if med_listings else None
    state = "normal"
    if ratio is not None:
        if ratio < CRASH_RATIO and today["median_price"] >= med_price:
            state = "crash"
        elif ratio > FLOOD_RATIO and today["median_price"] < med_price:
            state = "flood"
    return {"state": state, "listings_today": today["median_listings"], "listings_14d_median": med_listings,
            "listings_ratio": round(ratio, 2) if ratio is not None else None,
            "price_today": today["median_price"], "price_14d_median": int(med_price)}


def volatility(series: list[dict]) -> dict | None:
    prices = [s["median_price"] for s in series[-LOOKBACK_DAYS:] if s.get("median_price")]
    if len(prices) < MIN_DAYS["volatility"]:
        return None
    rets = [math.log(b / a) for a, b in zip(prices, prices[1:]) if a and b]
    if len(rets) < 2:
        return None
    sd = statistics.stdev(rets)
    level = "high" if sd > 0.15 else "medium" if sd > 0.06 else "low"
    return {"daily_sd_pct": round(sd * 100, 1), "max_drawdown_pct": round(max_drawdown(prices), 1),
            "level": level, "days_used": len(prices)}


def weekly_cycle(series: list[dict]) -> dict | None:
    """Median price by weekday, as % of a centred 7-day median (so a steady trend is not read as a cycle).

    Reported as reliable only if the cheapest and dearest days repeat in every full week of the lookback.
    """
    pts = {_day_index(s["day"]): s["median_price"] for s in series if s.get("median_price")}
    if len(pts) < MIN_DAYS["cycle"]:
        return None
    rel_by_week: dict[int, dict[int, float]] = {}
    for idx, price in pts.items():
        window = [pts[j] for j in range(idx - 3, idx + 4) if j in pts]
        if len(window) < 4:
            continue
        rel = price / statistics.median(window) * 100
        dow = (idx + 3) % 7  # 1970-01-01 was a Thursday; 0 = Monday
        rel_by_week.setdefault((idx + 3) // 7, {})[dow] = rel
    weeks = [rel_by_week[k] for k in sorted(rel_by_week) if len(rel_by_week[k]) >= 5]
    if len(weeks) < 2:
        return None
    rel: dict[int, list[float]] = {i: [] for i in range(7)}
    for week in weeks:
        for dow, v in week.items():
            rel[dow].append(v)
    profile = {WEEKDAYS[d]: round(statistics.median(v), 1) for d, v in rel.items() if v}
    cheapest = min(profile, key=profile.get)
    dearest = max(profile, key=profile.get)
    c_idx, d_idx = WEEKDAYS.index(cheapest), WEEKDAYS.index(dearest)
    recent = weeks[-max(2, LOOKBACK_DAYS // 7):]
    holds = sum(1 for w in recent if c_idx in w and d_idx in w and w[c_idx] < 99 and w[d_idx] > 101)
    spread = profile[dearest] - profile[cheapest]
    return {"profile_pct": profile, "cheapest_day": cheapest, "dearest_day": dearest,
            "spread_pct": round(spread, 1), "weeks_holding": holds, "weeks_checked": len(recent),
            "reliable": holds >= 2 and holds == len(recent) and spread >= 5}


def demand_shift(region: list[dict]) -> dict | None:
    vals = [r["sold_per_day"] for r in region[-LOOKBACK_DAYS:] if r.get("sold_per_day") is not None]
    if len(vals) < MIN_DAYS["demand"]:
        return None
    recent = statistics.median(vals[-7:])
    base = statistics.median(vals)
    change = (recent / base - 1) * 100 if base else None
    state = "flat"
    if change is not None:
        state = "rising" if change >= 20 else "falling" if change <= -20 else "flat"
    return {"sold_per_day_7d": recent, "sold_per_day_long": base,
            "change_pct": round(change, 1) if change is not None else None, "state": state}


# ---------------------------------------------------------------- flags

def quality_flags(*, series: list[dict], scan: dict | None, region_latest: dict | None,
                  realm_hist: int | None, realm_age_h: float | None, region_age_h: float | None,
                  days_needed: int = MIN_DAYS["trend"]) -> list[dict]:
    flags = []
    recent = series[-7:]
    listings = scan["num_auctions"] if scan else None
    scans_7d = sum(s.get("scans") or 0 for s in recent)
    if (listings is not None and listings <= 2) or scans_7d < 5:
        flags.append({"flag": "thin", "why": f"{listings if listings is not None else '?'} listing(s) now, "
                                            f"{scans_7d} scan(s) in 7 days"})
    if scan and listings is None:
        flags.append({"flag": "no_listing_counts",
                      "why": "TSM public data has prices only; supply signals need AppData.lua"})
    region_value = (region_latest or {}).get("region_market_value")
    price = scan["min_buyout"] if scan else None
    if price and region_value and price > 3 * region_value:
        flags.append({"flag": "suspicious", "why": "lowest price is over 3x the region value"})
    if realm_hist and region_value and max(realm_hist, region_value) > 3 * min(realm_hist, region_value):
        flags.append({"flag": "suspicious", "why": "realm and region values differ by over 3x"})
    rate = sale_rate((region_latest or {}).get("sale_pct"))
    if rate is not None and rate < 0.10:
        flags.append({"flag": "suspicious", "why": f"region sale rate {rate:.0%} (under 10%)"})
    if realm_age_h is not None and realm_age_h > STALE_REALM_HOURS:
        flags.append({"flag": "stale", "why": f"realm scan is {realm_age_h:.0f} h old"})
    if region_age_h is not None and region_age_h > STALE_REGION_HOURS:
        flags.append({"flag": "stale", "why": f"region data is {region_age_h:.0f} h old"})
    priced_days = len([s for s in series if s.get("median_price")])
    if priced_days < days_needed:
        flags.append({"flag": "young_history",
                      "why": f"{priced_days} day(s) archived, trends need {days_needed}; using TSM historical"})
    return flags


# ---------------------------------------------------------------- reports

@dataclass
class ItemReport:
    item: str
    realm: str | None
    latest: dict | None = None
    baseline: dict = field(default_factory=dict)
    trend_7d: dict | None = None
    trend_long: dict | None = None
    supply: dict | None = None
    volatility: dict | None = None
    cycle: dict | None = None
    demand: dict | None = None
    flags: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()

    def flag_names(self) -> set[str]:
        return {f["flag"] for f in self.flags}


def item_report(conn: sqlite3.Connection, item, realm: str | None = None, now: int | None = None) -> ItemReport:
    now = int(now if now is not None else time.time())
    realm = realm or default_realm(conn)
    report = ItemReport(item=normalize_item(item), realm=realm)
    iid = store.item_id(conn, item)
    if iid is None or realm is None:
        report.flags.append({"flag": "young_history", "why": "item not in the archive yet"})
        return report
    since_day = store.day_of(now - LOOKBACK_DAYS * 86400)
    series = daily_series(conn, iid, realm, since_day)
    region = region_series(conn, iid, now - LOOKBACK_DAYS * 86400)
    scan = latest_scan(conn, iid, realm)
    hist = latest_realm_hist(conn, iid, realm)
    region_latest = region[-1] if region else None
    realm_t = last_sync(conn, "realm_scan", realm)
    region_t = last_sync(conn, "region_daily")
    report.latest = scan
    report.baseline = {"realm_historical": hist, **{k: v for k, v in (region_latest or {}).items() if k != "day"}}
    report.trend_7d = price_trend(series, 7)
    report.trend_long = price_trend(series, LOOKBACK_DAYS)
    report.supply = supply_signal(series)
    report.volatility = volatility(series)
    report.cycle = weekly_cycle(series)
    report.demand = demand_shift(region)
    report.flags = quality_flags(
        series=series, scan=scan, region_latest=region_latest, realm_hist=hist,
        realm_age_h=(now - realm_t) / 3600 if realm_t else None,
        region_age_h=(now - region_t) / 3600 if region_t else None,
    )
    return report


def scan_trends(conn: sqlite3.Connection, realm: str | None = None, now: int | None = None,
                min_pct: float = TREND_FLAG_PCT_PER_WEEK, limit: int = 20,
                min_price: int = 0) -> dict:
    """Movers across all items: rising, falling, supply crashes and floods."""
    now = int(now if now is not None else time.time())
    realm = realm or default_realm(conn)
    out = {"realm": realm, "rising": [], "falling": [], "crash": [], "flood": []}
    if realm is None:
        return out
    since_day = store.day_of(now - LOOKBACK_DAYS * 86400)
    rows = conn.execute(
        """SELECT k.item, d.item_id, d.day, d.median_price, d.median_listings, d.scans
           FROM realm_daily d JOIN item_key k ON k.id = d.item_id
           WHERE d.realm = ? AND d.day >= ? ORDER BY d.item_id, d.day""",
        (realm, since_day),
    ).fetchall()
    by_item: dict[str, list[dict]] = {}
    for r in rows:
        by_item.setdefault(r["item"], []).append(dict(r))
    for item, series in by_item.items():
        if len(series) < MIN_DAYS["trend"]:
            continue
        last_price = series[-1].get("median_price") or 0
        if last_price < min_price:
            continue
        t = price_trend(series, LOOKBACK_DAYS)
        if t and abs(t["pct_per_week"]) >= min_pct:
            entry = {"item": item, "price": last_price, **t}
            out["rising" if t["pct_per_week"] > 0 else "falling"].append(entry)
        s = supply_signal(series)
        if s and s["state"] in ("crash", "flood"):
            out[s["state"]].append({"item": item, **s})
    out["rising"].sort(key=lambda e: -e["pct_per_week"])
    out["falling"].sort(key=lambda e: e["pct_per_week"])
    out["crash"].sort(key=lambda e: e["listings_ratio"])
    out["flood"].sort(key=lambda e: -e["listings_ratio"])
    for k in ("rising", "falling", "crash", "flood"):
        out[k] = out[k][:limit]
    return out
