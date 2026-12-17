"""Command line for the history archive.

    python -m tsmadv archive [--appdata PATH] [--quiet]
    python -m tsmadv archive-status
    python -m tsmadv history <item> [--days 30] [--realm NAME] [--scans HOURS]

Every command takes --json (machine-readable output) and --db PATH.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone

from . import store
from .appdata import AppDataError, find_appdata


def gold(copper) -> str:
    if copper is None:
        return "-"
    copper = int(copper)
    sign = "-" if copper < 0 else ""
    copper = abs(copper)
    g, rest = divmod(copper, 10000)
    s, c = divmod(rest, 100)
    if g:
        return f"{sign}{g:,}g {s:02d}s"
    if s:
        return f"{sign}{s}s {c:02d}c"
    return f"{sign}{c}c"


def _when(ts) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else "-"


def cmd_archive(args) -> int:
    path = find_appdata(args.appdata)
    if not path.exists():
        print(f"AppData.lua not found at {path}. Pass --appdata or set TSM_APPDATA.", file=sys.stderr)
        return 2
    conn = store.connect(args.db)
    try:
        result = store.archive_file(conn, path)
    except AppDataError as exc:
        print(f"Could not parse {path}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result.as_dict(), indent=2))
    elif not args.quiet or result.added:
        print(f"Archived {len(result.added)} new dataset(s), {result.rows_added:,} rows; "
              f"{len(result.skipped)} already stored.")
        for a in result.added:
            print(f"  + {a['kind']:<28} {a['realm']:<24} {_when(a['download_time'])}  {a['rows']:,} rows")
        if result.raw_rows_pruned:
            print(f"  pruned {result.raw_rows_pruned:,} raw scan rows older than {store.RAW_RETENTION_DAYS} days")
    return 0


def cmd_status(args) -> int:
    conn = store.connect(args.db)
    info = store.status(conn)
    if args.json:
        print(json.dumps(info, indent=2))
        return 0
    if not info["datasets"]:
        print("Archive is empty. Run: python -m tsmadv archive")
        return 0
    print(f"{info['items_seen']:,} items seen, {info['days_with_realm_scans']} day(s) of realm scans\n")
    print(f"{'dataset':<26} {'realm':<24} {'syncs':>5} {'days':>5} {'last sync':>20} {'age h':>6}")
    for d in info["datasets"]:
        print(f"{d['kind']:<26} {d['realm']:<24} {d['syncs']:>5} {d['days_covered']:>5} "
              f"{_when(d['last']):>20} {d['age_hours']:>6}")
    return 0


def cmd_history(args) -> int:
    conn = store.connect(args.db)
    if args.scans:
        rows = store.scans(conn, args.item, hours=args.scans)
        if args.json:
            print(json.dumps(rows, indent=2))
            return 0
        if not rows:
            print(f"No scans for {args.item} in the last {args.scans} h.")
            return 0
        print(f"{'time':<20} {'dataset':<24} {'min buyout':>14} {'listings':>8} {'mkt recent':>14}")
        for r in rows:
            print(f"{_when(r['download_time']):<20} {r['kind']:<24} {gold(r['min_buyout']):>14} "
                  f"{r['num_auctions'] if r['num_auctions'] is not None else '-':>8} "
                  f"{gold(r['market_value_recent'] or r['market_value']):>14}")
        return 0
    data = store.history(conn, args.item, days=args.days, realm=args.realm)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    if not data["days"]:
        print(f"No history for {data['item']} yet.")
        return 0
    print(f"History for {data['item']}, last {args.days} days (prices per unit)\n")
    print(f"{'day':<11} {'median':>13} {'low':>13} {'list med':>8} {'scans':>5} "
          f"{'realm hist':>13} {'region mkt':>13} {'sold/day':>8} {'sale %':>6}")
    for d in data["days"]:
        listings = d.get("median_listings")
        print(f"{d['day']:<11} {gold(d.get('median_price')):>13} {gold(d.get('min_price')):>13} "
              f"{(f'{listings:g}' if listings is not None else '-'):>8} {d.get('scans', '-'):>5} "
              f"{gold(d.get('historical')):>13} {gold(d.get('region_market_value')):>13} "
              f"{d.get('sold_per_day', '-'):>8} {d.get('sale_pct', '-'):>6}")
    young = len([d for d in data["days"] if d.get("scans")])
    if young < 7:
        print(f"\nYoung history: {young} day(s) of realm scans; trends need 7+.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable output")
    common.add_argument("--db", help="SQLite file (default: market.db beside the code, or $TSM_ADVISOR_DB)")

    parser = argparse.ArgumentParser(prog="tsmadv", description="TSM market history archive")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("archive", parents=[common], help="store any new TSM datasets from AppData.lua")
    p.add_argument("--appdata", help="path to AppData.lua (default: $TSM_APPDATA or the _forever_ folder)")
    p.add_argument("--quiet", action="store_true", help="print nothing when there is nothing new")
    p.set_defaults(func=cmd_archive)

    p = sub.add_parser("archive-status", parents=[common], help="what the archive holds and how fresh it is")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("history", parents=[common], help="daily history for one item")
    p.add_argument("item", help="item id or TSM item string, e.g. 2589 or i:2589")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--realm", help="only this realm, e.g. 'Roleplay PvP-Alliance'")
    p.add_argument("--scans", type=int, metavar="HOURS", help="show raw scans for the last HOURS instead")
    p.set_defaults(func=cmd_history)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
