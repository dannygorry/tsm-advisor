"""Curated event calendar and event-to-item rules.

Events (patches, raids, phases, profession changes, holidays) are added by
hand or through chat, each with a source link. No site is scraped:
warcraft.wiki.gg's robots.txt and wiki.gg's terms forbid automated access.

rules.json links event tags to item categories with a demand window:
demand starts `lead_days` before the event, peaks over `peak_days` after it,
then fades over `decay_days`.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "rules.json"
SEED_PATH = ROOT / "events.seed.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS event (
    id INTEGER PRIMARY KEY,
    starts_on TEXT NOT NULL,
    ends_on TEXT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    tags TEXT NOT NULL,
    certainty TEXT NOT NULL DEFAULT 'announced',
    source_url TEXT,
    notes TEXT,
    added_at INTEGER NOT NULL,
    UNIQUE (starts_on, title)
);
"""
CERTAINTY = ("announced", "estimated", "rumoured")


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _check_date(text: str) -> str:
    return date.fromisoformat(text).isoformat()


def add(conn: sqlite3.Connection, starts_on: str, kind: str, title: str, tags: list[str],
        ends_on: str | None = None, certainty: str = "announced", source_url: str | None = None,
        notes: str | None = None, now: int | None = None) -> int | None:
    """Add an event; returns its id, or None if the same date and title already exist."""
    ensure_schema(conn)
    if certainty not in CERTAINTY:
        raise ValueError(f"certainty must be one of {', '.join(CERTAINTY)}")
    tags = sorted({t.strip().lower() for t in tags if t.strip()} | {kind.strip().lower()})
    try:
        cur = conn.execute(
            """INSERT INTO event (starts_on, ends_on, kind, title, tags, certainty, source_url, notes, added_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (_check_date(starts_on), _check_date(ends_on) if ends_on else None, kind.strip().lower(), title,
             json.dumps(tags), certainty, source_url, notes, int(now if now is not None else time.time())),
        )
    except sqlite3.IntegrityError:
        return None
    conn.commit()
    return cur.lastrowid


def remove(conn: sqlite3.Connection, event_id: int) -> bool:
    ensure_schema(conn)
    cur = conn.execute("DELETE FROM event WHERE id = ?", (event_id,))
    conn.commit()
    return cur.rowcount > 0


def list_events(conn: sqlite3.Connection, since: str | None = None) -> list[dict]:
    ensure_schema(conn)
    sql, params = "SELECT * FROM event", []
    if since:
        sql += " WHERE COALESCE(ends_on, starts_on) >= ?"
        params.append(since)
    out = []
    for r in conn.execute(sql + " ORDER BY starts_on, id", params):
        e = dict(r)
        e["tags"] = json.loads(e["tags"])
        out.append(e)
    return out


def seed(conn: sqlite3.Connection, path: Path = SEED_PATH) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    added = 0
    for e in data["events"]:
        if add(conn, e["starts_on"], e["kind"], e["title"], e.get("tags", []), e.get("ends_on"),
               e.get("certainty", "announced"), e.get("source_url"), e.get("notes")) is not None:
            added += 1
    return added


# ---------------------------------------------------------------- rules

def load_rules(path: Path = RULES_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def demand_phase(rule: dict, event_day: date, today: date) -> tuple[str, float] | None:
    """Where `today` sits in a rule's window around an event, and a 0-1 demand weight."""
    delta = (today - event_day).days
    lead, peak, decay = rule.get("lead_days", 14), rule.get("peak_days", 7), rule.get("decay_days", 14)
    if -lead <= delta < 0:
        return "build_up", round(0.5 + 0.5 * (lead + delta) / lead, 2)
    if 0 <= delta < peak:
        return "peak", 1.0
    if peak <= delta < peak + decay:
        return "fading", round(1 - (delta - peak) / decay, 2)
    return None


def impacts(conn: sqlite3.Connection, today: date | None = None, horizon_days: int = 60,
            rules: dict | None = None) -> list[dict]:
    """Event rules active now or starting within `horizon_days`, with the categories they move."""
    rules = rules or load_rules()
    today = today or datetime.now(timezone.utc).date()
    out = []
    for e in list_events(conn):
        event_day = date.fromisoformat(e["starts_on"])
        for tag in e["tags"]:
            rule = rules["event_rules"].get(tag)
            if not rule:
                continue
            phase = demand_phase(rule, event_day, today)
            days_until = (event_day - today).days
            if phase is None and not (0 < days_until - rule.get("lead_days", 14) <= horizon_days):
                continue
            certainty_weight = rules.get("certainty_weight", {}).get(e["certainty"], 1.0)
            out.append({
                "event_id": e["id"], "event": e["title"], "starts_on": e["starts_on"], "tag": tag,
                "certainty": e["certainty"], "days_until": days_until,
                "phase": phase[0] if phase else "upcoming",
                "weight": round((phase[1] if phase else 0.0) * rule.get("weight", 1.0) * certainty_weight, 2),
                "categories": rule["categories"],
                "buy_window": rule.get("lead_days", 14), "why": rule.get("why", ""),
            })
    out.sort(key=lambda x: (x["days_until"], x["event"]))
    return out


def profession_categories(professions: list[str], rules: dict | None = None) -> dict[str, list[str]]:
    """Category -> professions of yours that craft or gather it."""
    rules = rules or load_rules()
    out: dict[str, list[str]] = {}
    for prof in professions:
        spec = rules.get("professions", {}).get(prof, {})
        for cat in spec.get("makes", []) + spec.get("gathers", []) + spec.get("uses", []):
            out.setdefault(cat, [])
            if prof not in out[cat]:
                out[cat].append(prof)
    return out
