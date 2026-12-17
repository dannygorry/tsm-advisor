"""Item names and categories, cached in market.db.

Categories (flask, potion, herb, enchanting_mat, ...) drive the event rules.
They come from the Blizzard API's item class and subclass, with manual
overrides from rules.json for anything the API does not know (e.g. items new
in WoW Forever). Blizzard data is refreshed after 30 days, as its terms require.
"""

from __future__ import annotations

import sqlite3
import time

from . import store
from .appdata import normalize_item
from .blizzard import BlizzardClient, BlizzardError

CACHE_DAYS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS item (
    item TEXT PRIMARY KEY,
    name TEXT,
    class_name TEXT,
    subclass_name TEXT,
    quality TEXT,
    item_level INTEGER,
    required_level INTEGER,
    vendor_buy INTEGER,
    vendor_sell INTEGER,
    category TEXT,
    source TEXT NOT NULL,
    fetched_at INTEGER NOT NULL
);
"""

# (class, subclass) -> category. Subclass None matches any subclass of the class.
CATEGORY_MAP = [
    (("Consumable", "Flask"), "flask"),
    (("Consumable", "Elixir"), "elixir"),
    (("Consumable", "Potion"), "potion"),
    (("Consumable", "Food & Drink"), "food"),
    (("Consumable", "Bandage"), "bandage"),
    (("Consumable", "Item Enhancement"), "enhancement"),
    (("Consumable", "Scroll"), "scroll"),
    (("Consumable", None), "consumable"),
    (("Trade Goods", "Herb"), "herb"),
    (("Trade Goods", "Metal & Stone"), "ore_bar"),
    (("Trade Goods", "Cloth"), "cloth"),
    (("Trade Goods", "Leather"), "leather"),
    (("Trade Goods", "Enchanting"), "enchanting_mat"),
    (("Trade Goods", "Elemental"), "elemental"),
    (("Trade Goods", "Meat"), "cooking_mat"),
    (("Trade Goods", "Cooking"), "cooking_mat"),
    (("Trade Goods", "Parts"), "engineering_part"),
    (("Trade Goods", "Explosives"), "engineering_part"),
    (("Trade Goods", "Jewelcrafting"), "gem"),
    (("Gem", None), "gem"),
    (("Trade Goods", None), "trade_goods"),
    (("Reagent", None), "reagent"),
    (("Recipe", None), "recipe"),
    (("Weapon", None), "gear"),
    (("Armor", None), "gear"),
    (("Container", None), "bag"),
    (("Projectile", None), "ammo"),
]


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def categorize(class_name: str | None, subclass_name: str | None) -> str | None:
    for (cls, sub), category in CATEGORY_MAP:
        if class_name == cls and (sub is None or sub == subclass_name):
            return category
    return None


def _item_number(item: str) -> int | None:
    item = normalize_item(item)
    if not item.startswith("i:"):
        return None
    head = item[2:].split(":")[0]
    return int(head) if head.isdigit() else None


def from_api(item: str, data: dict, now: int) -> dict:
    cls = (data.get("item_class") or {}).get("name")
    sub = (data.get("item_subclass") or {}).get("name")
    return {
        "item": normalize_item(item), "name": data.get("name"),
        "class_name": cls, "subclass_name": sub,
        "quality": (data.get("quality") or {}).get("type"),
        "item_level": data.get("level"), "required_level": data.get("required_level"),
        "vendor_buy": data.get("purchase_price"), "vendor_sell": data.get("sell_price"),
        "category": categorize(cls, sub),
        "source": f"blizzard:{data.get('_namespace', '?')}", "fetched_at": now,
    }


def save(conn: sqlite3.Connection, row: dict) -> None:
    ensure_schema(conn)
    cols = list(row)
    conn.execute(f"INSERT OR REPLACE INTO item ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                 [row[c] for c in cols])


def get(conn: sqlite3.Connection, item) -> dict | None:
    ensure_schema(conn)
    row = conn.execute("SELECT * FROM item WHERE item = ?", (normalize_item(item),)).fetchone()
    return dict(row) if row else None


def category_of(conn: sqlite3.Connection, item, overrides: dict | None = None) -> str | None:
    item = normalize_item(item)
    if overrides and item in overrides:
        return overrides[item]
    row = get(conn, item)
    return row["category"] if row else None


def needing_fetch(conn: sqlite3.Connection, now: int | None = None, limit: int | None = None) -> list[str]:
    """Archived items with no cache entry, or with Blizzard data older than CACHE_DAYS."""
    ensure_schema(conn)
    now = int(now if now is not None else time.time())
    cutoff = now - CACHE_DAYS * 86400
    sql = """SELECT k.item FROM item_key k LEFT JOIN item i ON i.item = k.item
             WHERE (i.item IS NULL OR (i.source = 'tsm' AND i.category IS NULL)
                    OR (i.source LIKE 'blizzard%' AND i.fetched_at < ?)
                    OR (i.source = 'missing' AND i.fetched_at < ?))
               AND k.item LIKE 'i:%' ORDER BY k.id"""
    rows = [r["item"] for r in conn.execute(sql, (cutoff, now - 7 * 86400))]
    return rows[:limit] if limit else rows


def fetch(conn: sqlite3.Connection, client: BlizzardClient, items: list[str], now: int | None = None,
          progress=None) -> dict:
    now = int(now if now is not None else time.time())
    ensure_schema(conn)
    result = {"fetched": 0, "unknown": 0, "errors": []}
    for n, item in enumerate(items, 1):
        number = _item_number(item)
        if number is None:
            continue
        try:
            data = client.item(number)
        except BlizzardError as exc:
            result["errors"].append(f"{item}: {exc}")
            if len(result["errors"]) >= 5:
                break
            continue
        if data:
            save(conn, from_api(item, data, now))
            result["fetched"] += 1
        else:
            # Remember the miss for a week so we don't ask again every run.
            save(conn, {"item": normalize_item(item), "source": "missing", "fetched_at": now})
            result["unknown"] += 1
        if n % 50 == 0:
            conn.commit()
            if progress:
                progress(n, len(items))
    conn.commit()
    result["namespace"] = client.namespace_used
    return result


def purge_expired(conn: sqlite3.Connection, now: int | None = None) -> int:
    """Delete Blizzard data older than the terms allow when it could not be refreshed."""
    ensure_schema(conn)
    now = int(now if now is not None else time.time())
    cur = conn.execute("DELETE FROM item WHERE source LIKE 'blizzard%' AND fetched_at < ?",
                       (now - CACHE_DAYS * 86400,))
    return cur.rowcount


def new_items(conn: sqlite3.Connection, days: int = 7, now: int | None = None) -> list[dict]:
    """Items whose first appearance in the archive is within the last `days` days."""
    now = int(now if now is not None else time.time())
    ensure_schema(conn)
    first_seen = """SELECT r.item_id, MIN(s.download_time) AS first_seen
                    FROM realm_scan r JOIN snapshot s ON s.id = r.snapshot_id GROUP BY r.item_id"""
    # realm_scan is pruned after 90 days; realm_daily holds the long memory.
    rows = conn.execute(
        f"""SELECT k.item, f.first_seen, i.name, i.category,
                   (SELECT MIN(day) FROM realm_daily d WHERE d.item_id = k.id) AS first_day
            FROM ({first_seen}) f JOIN item_key k ON k.id = f.item_id
            LEFT JOIN item i ON i.item = k.item
            WHERE f.first_seen >= ?
            ORDER BY f.first_seen DESC""",
        (now - days * 86400,),
    ).fetchall()
    cutoff_day = store.day_of(now - days * 86400)
    return [dict(r) for r in rows if (r["first_day"] or "9999") >= cutoff_day]
