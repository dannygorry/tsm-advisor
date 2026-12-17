"""TradeSkillMaster's free public price files for WoW Forever.

    https://public-data.tradeskillmaster.com/forever/<region>/realm/<type>-<faction>/items.csv
        itemId,name,marketValue,minBuyout,recent,historical,updatedAt     (about every 3 hours)
    https://public-data.tradeskillmaster.com/forever/<region>/region/items.csv
        itemId,name,marketValue,historical,avgSalePrice,saleRate,soldPerDay,updatedAt   (daily)

Terms (https://tradeskillmaster.com/public-data): free for personal tools; credit
"Pricing data from TradeSkillMaster"; do not sell or republish the data in bulk;
download each file at most once per update. This module sends conditional
requests (ETag / Last-Modified) and never asks for the same file more than once
an hour unless forced.

The files have prices but no listing counts, so supply signals need AppData.lua.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime

from . import items, store
from .appdata import Dataset

BASE = "https://public-data.tradeskillmaster.com/forever"
USER_AGENT = "tsm-advisor/0.1 (personal tool; https://github.com/dannygorry/tsm-advisor)"
ATTRIBUTION = "Pricing data from TradeSkillMaster (https://tradeskillmaster.com)"
MIN_INTERVAL = 3600
DEFAULT_REALM = "roleplay-pvp-alliance"
DEFAULT_REGION = "us"
REALM_TYPES = {"normal": "Normal", "pvp": "PvP", "roleplay": "Roleplay", "roleplay-pvp": "Roleplay PvP"}


def realm_label(slug: str) -> str:
    """roleplay-pvp-alliance -> 'Roleplay PvP-Alliance', the name AppData.lua uses."""
    kind, _, faction = slug.rpartition("-")
    if kind not in REALM_TYPES or faction not in ("alliance", "horde"):
        raise ValueError(f"unknown realm slug {slug!r}; use e.g. roleplay-pvp-alliance or normal-horde")
    return f"{REALM_TYPES[kind]}-{faction.capitalize()}"


def region_label(region: str) -> str:
    return f"Forever-{region.upper()}"


def realm_url(region: str, slug: str) -> str:
    return f"{BASE}/{region}/realm/{slug}/items.csv"


def region_url(region: str) -> str:
    return f"{BASE}/{region}/region/items.csv"


# ---------------------------------------------------------------- parsing

def _int(v):
    if v in (None, ""):
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def _float(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _ts(text: str | None) -> int | None:
    if not text:
        return None
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def parse_realm_csv(text: str, realm: str, fallback_time: int | None = None) -> tuple[list[Dataset], dict]:
    """Realm file -> a price dataset (realm_scan) and a historical dataset (realm_hist), plus item names."""
    rows = list(csv.DictReader(io.StringIO(text)))
    t = max((_ts(r.get("updatedAt")) or 0 for r in rows), default=0) or fallback_time
    scan_rows, hist_rows, names = [], [], {}
    for r in rows:
        item = f"i:{r['itemId']}" if r.get("itemId") else None
        if not item:
            continue
        if r.get("name"):
            names[item] = r["name"]
        scan_rows.append({"itemString": item, "minBuyout": _int(r.get("minBuyout")),
                          "marketValue": _int(r.get("marketValue")), "marketValueRecent": _int(r.get("recent"))})
        if r.get("historical"):
            hist_rows.append({"itemString": item, "historical": _int(r["historical"])})
    datasets = [
        Dataset(tag="PUBLIC_REALM_SCAN", realm=realm, download_time=t,
                fields=["itemString", "minBuyout", "marketValue", "marketValueRecent"], rows=scan_rows),
        Dataset(tag="PUBLIC_REALM_HISTORICAL", realm=realm, download_time=t,
                fields=["itemString", "historical"], rows=hist_rows),
    ]
    return datasets, names


def parse_region_csv(text: str, region: str, fallback_time: int | None = None) -> tuple[list[Dataset], dict]:
    rows = list(csv.DictReader(io.StringIO(text)))
    t = max((_ts(r.get("updatedAt")) or 0 for r in rows), default=0) or fallback_time
    out, names = [], {}
    for r in rows:
        if not r.get("itemId"):
            continue
        item = f"i:{r['itemId']}"
        if r.get("name"):
            names[item] = r["name"]
        rate = _float(r.get("saleRate"))
        if rate is not None and rate <= 1:
            rate *= 100  # stored as a percent, like AppData's regionSalePercent
        out.append({"itemString": item, "regionMarketValue": _int(r.get("marketValue")),
                    "regionHistorical": _int(r.get("historical")), "regionSale": _int(r.get("avgSalePrice")),
                    "regionSalePercent": rate, "regionSoldPerDay": _float(r.get("soldPerDay"))})
    return [Dataset(tag="PUBLIC_REGION", realm=region, download_time=t,
                    fields=["itemString", "regionMarketValue", "regionHistorical", "regionSale",
                            "regionSalePercent", "regionSoldPerDay"], rows=out)], names


# ---------------------------------------------------------------- downloading

def _meta_get(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else {}


def _meta_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, json.dumps(value)))


def download(conn: sqlite3.Connection, url: str, now: int, force: bool = False, opener=None):
    """Conditional GET. Returns (status, text or None, last_modified_ts or None)."""
    state = _meta_get(conn, f"http:{url}")
    if not force and now - state.get("last_attempt", 0) < MIN_INTERVAL:
        return "too_soon", None, None
    headers = {"User-Agent": USER_AGENT, "Accept": "text/csv"}
    if state.get("etag"):
        headers["If-None-Match"] = state["etag"]
    if state.get("last_modified"):
        headers["If-Modified-Since"] = state["last_modified"]
    state["last_attempt"] = now
    req = urllib.request.Request(url, headers=headers)
    try:
        resp = (opener or urllib.request.urlopen)(req, timeout=60)
        with resp:
            body = resp.read().decode("utf-8-sig")
            state["etag"] = resp.headers.get("ETag")
            state["last_modified"] = resp.headers.get("Last-Modified")
            status = 200
    except urllib.error.HTTPError as exc:
        _meta_set(conn, f"http:{url}", state)
        conn.commit()
        if exc.code == 304:
            return "not_modified", None, None
        return f"http_{exc.code}", None, None
    _meta_set(conn, f"http:{url}", state)
    conn.commit()
    lm = None
    if state.get("last_modified"):
        from email.utils import parsedate_to_datetime
        try:
            lm = int(parsedate_to_datetime(state["last_modified"]).timestamp())
        except (TypeError, ValueError):
            lm = None
    return status, body, lm


def save_names(conn: sqlite3.Connection, names: dict, now: int) -> None:
    items.ensure_schema(conn)
    conn.executemany(
        """INSERT INTO item (item, name, source, fetched_at) VALUES (?, ?, 'tsm', ?)
           ON CONFLICT(item) DO UPDATE SET name = COALESCE(item.name, excluded.name)""",
        [(k, v, now) for k, v in names.items()],
    )


def fetch(conn: sqlite3.Connection, region: str = DEFAULT_REGION, realms: list[str] | None = None,
          include_region: bool = True, force: bool = False, now: int | None = None, opener=None) -> dict:
    """Download the realm (and region) files that changed and archive them."""
    now = int(now if now is not None else time.time())
    realms = realms or [DEFAULT_REALM]
    report = {"files": [], "archived": None}
    datasets: list[Dataset] = []
    targets = [(realm_url(region, s), "realm", realm_label(s)) for s in realms]
    if include_region:
        targets.append((region_url(region), "region", region_label(region)))
    for url, kind, label in targets:
        status, text, lm = download(conn, url, now, force=force, opener=opener)
        entry = {"url": url, "status": status}
        if text is not None:
            parse = parse_realm_csv if kind == "realm" else parse_region_csv
            ds, names = parse(text, label, fallback_time=lm or now)
            save_names(conn, names, now)
            datasets.extend(ds)
            entry["rows"] = len(ds[0].rows)
        report["files"].append(entry)
    if datasets:
        result = store.ingest(conn, datasets, now=now)
        report["archived"] = result.as_dict()
    conn.commit()
    return report
