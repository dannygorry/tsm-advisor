"""SQLite market history.

AppData.lua is overwritten on every TSM sync, so each dataset is archived once
per (kind, realm, downloadTime). Money stays in copper as integers and times
in Unix seconds UTC.

Tables
  snapshot      one row per dataset sync; the unique key is the dedupe
  item_key      item string <-> small integer id, to keep the big tables small
  realm_scan    hourly realm price and listings (raw rows kept RAW_RETENTION_DAYS)
  realm_hist    TSM's realm historical average (daily)
  region_daily  region value, historical, sale, sold/day and sale % (daily)
  realm_daily   daily roll-up of realm_scan, kept forever
"""

from __future__ import annotations

import json
import os
import sqlite3
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .appdata import Dataset, normalize_item

RAW_RETENTION_DAYS = 90
DEFAULT_DB = Path(__file__).resolve().parent.parent / "market.db"

# TSM field name -> (table, column). Anything else lands in the row's `extra` JSON.
FIELD_MAP = {
    "minBuyout": ("realm_scan", "min_buyout"),
    "numAuctions": ("realm_scan", "num_auctions"),
    "marketValueRecent": ("realm_scan", "market_value_recent"),
    "marketValue": ("realm_scan", "market_value"),
    "historical": ("realm_hist", "historical"),
    "regionMarketValue": ("region_daily", "region_market_value"),
    "regionHistorical": ("region_daily", "region_historical"),
    "regionSale": ("region_daily", "region_sale"),
    "regionSoldPerDay": ("region_daily", "sold_per_day"),
    "regionSalePercent": ("region_daily", "sale_pct"),
}
TABLE_COLUMNS = {
    "realm_scan": ["min_buyout", "num_auctions", "market_value_recent", "market_value"],
    "realm_hist": ["historical"],
    "region_daily": ["region_market_value", "region_historical", "region_sale", "sold_per_day", "sale_pct"],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    realm TEXT NOT NULL,
    download_time INTEGER NOT NULL,
    ingested_at INTEGER NOT NULL,
    row_count INTEGER NOT NULL,
    target TEXT NOT NULL,
    fields TEXT NOT NULL,
    UNIQUE (kind, realm, download_time)
);
CREATE INDEX IF NOT EXISTS snapshot_time ON snapshot (realm, kind, download_time);

CREATE TABLE IF NOT EXISTS item_key (
    id INTEGER PRIMARY KEY,
    item TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS realm_scan (
    snapshot_id INTEGER NOT NULL REFERENCES snapshot(id),
    item_id INTEGER NOT NULL,
    min_buyout INTEGER,
    num_auctions INTEGER,
    market_value_recent INTEGER,
    market_value INTEGER,
    extra TEXT,
    PRIMARY KEY (snapshot_id, item_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS realm_scan_item ON realm_scan (item_id);

CREATE TABLE IF NOT EXISTS realm_hist (
    snapshot_id INTEGER NOT NULL REFERENCES snapshot(id),
    item_id INTEGER NOT NULL,
    historical INTEGER,
    extra TEXT,
    PRIMARY KEY (snapshot_id, item_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS realm_hist_item ON realm_hist (item_id);

CREATE TABLE IF NOT EXISTS region_daily (
    snapshot_id INTEGER NOT NULL REFERENCES snapshot(id),
    item_id INTEGER NOT NULL,
    region_market_value INTEGER,
    region_historical INTEGER,
    region_sale INTEGER,
    sold_per_day REAL,
    sale_pct REAL,
    extra TEXT,
    PRIMARY KEY (snapshot_id, item_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS region_daily_item ON region_daily (item_id);

CREATE TABLE IF NOT EXISTS realm_daily (
    day TEXT NOT NULL,
    realm TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    median_price INTEGER,
    min_price INTEGER,
    max_price INTEGER,
    median_listings REAL,
    min_listings INTEGER,
    max_listings INTEGER,
    median_market_value INTEGER,
    scans INTEGER NOT NULL,
    PRIMARY KEY (realm, item_id, day)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def default_db_path() -> Path:
    return Path(os.environ.get("TSM_ADVISOR_DB") or DEFAULT_DB)


def connect(path: str | os.PathLike | None = None) -> sqlite3.Connection:
    path = Path(path) if path else default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', '1')")
    conn.commit()
    return conn


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def day_of(ts: int) -> str:
    # epoch + timedelta works for any timestamp; fromtimestamp() rejects negatives on Windows
    return (_EPOCH + timedelta(seconds=int(ts))).strftime("%Y-%m-%d")


def target_table(fields: list[str]) -> str:
    """Pick the table a dataset belongs in from its fields."""
    tables = {FIELD_MAP[f][0] for f in fields if f in FIELD_MAP}
    for preferred in ("region_daily", "realm_hist", "realm_scan"):
        if preferred in tables:
            return preferred
    return "realm_scan"


@dataclass
class ArchiveResult:
    added: list[dict] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    rows_added: int = 0
    days_rolled_up: int = 0
    raw_rows_pruned: int = 0

    def as_dict(self) -> dict:
        return {
            "added": self.added,
            "skipped": self.skipped,
            "rows_added": self.rows_added,
            "days_rolled_up": self.days_rolled_up,
            "raw_rows_pruned": self.raw_rows_pruned,
        }


class _ItemIds:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.cache = {row["item"]: row["id"] for row in conn.execute("SELECT id, item FROM item_key")}

    def get(self, item: str) -> int:
        item_id = self.cache.get(item)
        if item_id is None:
            item_id = self.conn.execute("INSERT INTO item_key (item) VALUES (?)", (item,)).lastrowid
            self.cache[item] = item_id
        return item_id


def ingest(conn: sqlite3.Connection, datasets: list[Dataset], now: int | None = None,
           retention_days: int = RAW_RETENTION_DAYS) -> ArchiveResult:
    """Store every dataset not seen before, refresh the daily roll-up, prune old raw scans."""
    now = int(now if now is not None else time.time())
    result = ArchiveResult()
    touched_days: set[tuple[str, str]] = set()
    with conn:
        ids = _ItemIds(conn)
        for ds in datasets:
            summary = {"kind": ds.kind, "realm": ds.realm, "download_time": ds.download_time,
                       "rows": len(ds.rows)}
            if ds.download_time is None or not ds.fields:
                result.skipped.append({**summary, "reason": "no downloadTime or fields"})
                continue
            table = target_table(ds.fields)
            try:
                cur = conn.execute(
                    "INSERT INTO snapshot (kind, realm, download_time, ingested_at, row_count, target, fields)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (ds.kind, ds.realm, ds.download_time, now, len(ds.rows), table, json.dumps(ds.fields)),
                )
            except sqlite3.IntegrityError:
                result.skipped.append({**summary, "reason": "already archived"})
                continue
            snapshot_id = cur.lastrowid
            _insert_rows(conn, ids, table, snapshot_id, ds)
            result.added.append({**summary, "table": table})
            result.rows_added += len(ds.rows)
            if table == "realm_scan":
                touched_days.add((ds.realm, day_of(ds.download_time)))
        cutoff_day = day_of(retention_cutoff(now, retention_days))
        for realm, day in sorted(touched_days):
            # A day past retention may already have lost raw rows; keep its existing roll-up.
            if day < cutoff_day and conn.execute(
                    "SELECT 1 FROM realm_daily WHERE realm = ? AND day = ? LIMIT 1", (realm, day)).fetchone():
                continue
            rollup_day(conn, realm, day)
            result.days_rolled_up += 1
        result.raw_rows_pruned = prune_raw(conn, now, retention_days)
    return result


def _insert_rows(conn, ids: _ItemIds, table: str, snapshot_id: int, ds: Dataset) -> None:
    columns = TABLE_COLUMNS[table]
    mapped = {f: FIELD_MAP[f][1] for f in ds.fields if f in FIELD_MAP and FIELD_MAP[f][0] == table}
    leftover = [f for f in ds.fields if f != "itemString" and f not in mapped]
    sql = (f"INSERT OR REPLACE INTO {table} (snapshot_id, item_id, {', '.join(columns)}, extra)"
           f" VALUES ({', '.join('?' * (len(columns) + 3))})")
    batch = []
    for row in ds.rows:
        item = row.get("itemString")
        if item is None:
            continue
        values = {col: None for col in columns}
        for f, col in mapped.items():
            values[col] = _num(row.get(f))
        extra = {f: row[f] for f in leftover if row.get(f) is not None}
        batch.append((snapshot_id, ids.get(normalize_item(item)), *[values[c] for c in columns],
                      json.dumps(extra, separators=(",", ":")) if extra else None))
    conn.executemany(sql, batch)


def _num(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        return float(value) if "." in str(value) else int(value)
    except (TypeError, ValueError):
        return None


def rollup_day(conn: sqlite3.Connection, realm: str, day: str) -> None:
    """Recompute realm_daily for one realm and UTC day from the raw scans."""
    start = int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    end = start + 86400
    rows = conn.execute(
        """SELECT r.item_id, r.min_buyout, r.num_auctions, r.market_value_recent, r.market_value
           FROM realm_scan r JOIN snapshot s ON s.id = r.snapshot_id
           WHERE s.realm = ? AND s.download_time >= ? AND s.download_time < ?
             AND s.target = 'realm_scan'""",
        (realm, start, end),
    ).fetchall()
    if not rows:
        return
    per_item: dict[int, dict[str, list]] = defaultdict(lambda: {"price": [], "listings": [], "mv": [], "n": 0})
    for row in rows:
        bucket = per_item[row["item_id"]]
        # Only scans that report listings count as a scan of the auction house.
        if row["num_auctions"] is not None or row["min_buyout"] is not None:
            bucket["n"] += 1
        if row["min_buyout"]:
            bucket["price"].append(row["min_buyout"])
        if row["num_auctions"] is not None:
            bucket["listings"].append(row["num_auctions"])
        mv = row["market_value_recent"] or row["market_value"]
        if mv:
            bucket["mv"].append(mv)
    conn.execute("DELETE FROM realm_daily WHERE realm = ? AND day = ?", (realm, day))
    out = []
    for item_id, b in per_item.items():
        price, listings, mv = b["price"], b["listings"], b["mv"]
        out.append((
            day, realm, item_id,
            int(statistics.median(price)) if price else None,
            min(price) if price else None,
            max(price) if price else None,
            float(statistics.median(listings)) if listings else None,
            min(listings) if listings else None,
            max(listings) if listings else None,
            int(statistics.median(mv)) if mv else None,
            b["n"],
        ))
    conn.executemany("INSERT INTO realm_daily VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", out)


def retention_cutoff(now: int, retention_days: int = RAW_RETENTION_DAYS) -> int:
    """Start of the oldest UTC day whose raw scans are still kept. Pruning goes by whole days."""
    t = now - retention_days * 86400
    return t - t % 86400


def prune_raw(conn: sqlite3.Connection, now: int, retention_days: int = RAW_RETENTION_DAYS) -> int:
    """Drop raw realm scans from days before the retention window; realm_daily keeps their summary."""
    cutoff = retention_cutoff(now, retention_days)
    cur = conn.execute(
        "DELETE FROM realm_scan WHERE snapshot_id IN (SELECT id FROM snapshot WHERE download_time < ?)",
        (cutoff,),
    )
    return cur.rowcount


def archive_file(conn: sqlite3.Connection, appdata_path, now: int | None = None) -> ArchiveResult:
    from .appdata import parse_file

    return ingest(conn, parse_file(appdata_path), now=now)


# ---------------------------------------------------------------- queries

def item_id(conn: sqlite3.Connection, item) -> int | None:
    row = conn.execute("SELECT id FROM item_key WHERE item = ?", (normalize_item(item),)).fetchone()
    return row["id"] if row else None


def status(conn: sqlite3.Connection, now: int | None = None) -> dict:
    now = int(now if now is not None else time.time())
    datasets = []
    for row in conn.execute(
        """SELECT kind, realm, COUNT(*) AS syncs, MIN(download_time) AS first, MAX(download_time) AS last,
                  SUM(row_count) AS rows
           FROM snapshot GROUP BY kind, realm ORDER BY realm, kind"""
    ):
        datasets.append({
            "kind": row["kind"], "realm": row["realm"], "syncs": row["syncs"],
            "first": row["first"], "last": row["last"], "rows": row["rows"],
            "age_hours": round((now - row["last"]) / 3600, 1),
            "days_covered": round((row["last"] - row["first"]) / 86400, 1),
        })
    days = conn.execute("SELECT COUNT(DISTINCT day) AS n FROM realm_daily").fetchone()["n"]
    items = conn.execute("SELECT COUNT(*) AS n FROM item_key").fetchone()["n"]
    return {"datasets": datasets, "days_with_realm_scans": days, "items_seen": items}


def history(conn: sqlite3.Connection, item, days: int = 30, realm: str | None = None,
            now: int | None = None) -> dict:
    """Daily history for one item: realm roll-up joined with realm historical and region data."""
    now = int(now if now is not None else time.time())
    iid = item_id(conn, item)
    out = {"item": normalize_item(item), "days": []}
    if iid is None:
        return out
    since = day_of(now - days * 86400)
    realm_clause = "AND realm = ?" if realm else ""
    params = [iid, since] + ([realm] if realm else [])
    by_day: dict[tuple[str, str], dict] = {}
    for row in conn.execute(
        f"""SELECT day, realm, median_price, min_price, max_price, median_listings, min_listings,
                   max_listings, median_market_value, scans
            FROM realm_daily WHERE item_id = ? AND day >= ? {realm_clause} ORDER BY day""",
        params,
    ):
        by_day[(row["day"], row["realm"])] = dict(row)

    def latest_per_day(table: str, columns: list[str], scope_realm: bool):
        clause = "AND s.realm = ?" if (realm and scope_realm) else ""
        q_params = [iid, now - days * 86400] + ([realm] if (realm and scope_realm) else [])
        result: dict[str, dict] = {}
        for row in conn.execute(
            f"""SELECT s.download_time, s.realm, {', '.join('t.' + c for c in columns)}
                FROM {table} t JOIN snapshot s ON s.id = t.snapshot_id
                WHERE t.item_id = ? AND s.download_time >= ? {clause}
                ORDER BY s.download_time""",
            q_params,
        ):
            entry = result.setdefault(day_of(row["download_time"]), {})
            for c in columns:
                if row[c] is not None:
                    entry[c] = row[c]
        return result

    hist = latest_per_day("realm_hist", ["historical"], True)
    region = latest_per_day("region_daily", TABLE_COLUMNS["region_daily"], False)
    all_days = sorted({d for d, _ in by_day} | set(hist) | set(region))
    for day in all_days:
        realm_rows = [v for (d, _), v in by_day.items() if d == day] or [{"day": day}]
        for base in realm_rows:
            merged = dict(base)
            merged.update(hist.get(day, {}))
            merged.update(region.get(day, {}))
            out["days"].append(merged)
    return out


def scans(conn: sqlite3.Connection, item, hours: int = 48, now: int | None = None) -> list[dict]:
    """Raw realm scans for one item over the last `hours`."""
    now = int(now if now is not None else time.time())
    iid = item_id(conn, item)
    if iid is None:
        return []
    return [dict(r) for r in conn.execute(
        """SELECT s.download_time, s.realm, s.kind, r.min_buyout, r.num_auctions,
                  r.market_value_recent, r.market_value
           FROM realm_scan r JOIN snapshot s ON s.id = r.snapshot_id
           WHERE r.item_id = ? AND s.download_time >= ? ORDER BY s.download_time""",
        (iid, now - hours * 3600),
    )]
