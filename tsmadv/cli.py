"""Command line for the history archive.

    python -m tsmadv archive [--appdata PATH] [--quiet]
    python -m tsmadv fetch-public [--realm roleplay-pvp-alliance] [--region us]   # TSM's free price files
    python -m tsmadv archive-status
    python -m tsmadv history <item> [--days 30] [--realm NAME] [--scans HOURS]
    python -m tsmadv trends [--min-pct 10] [--limit 20] [--min-price COPPER]
    python -m tsmadv report <item>      # all signals and data-quality flags for one item
    python -m tsmadv cycles <item>      # weekday price pattern
    python -m tsmadv chars [list|add|profs|on|off|toggle|remove|profile] ...
    python -m tsmadv items fetch|show|new|set ...   # names and categories (Blizzard API)
    python -m tsmadv event add|list|remove|seed ...  # curated event calendar
    python -m tsmadv outlook                         # which categories upcoming events move
    python -m tsmadv predict [--mine] [--limit 15]   # best flips, stockpiles and sells (logged)
    python -m tsmadv advise <item>                   # one call with evidence (logged)
    python -m tsmadv score | scorecard               # judge past calls

Every command takes --json (machine-readable output) and --db PATH.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone

from . import events, items, predict, store, trends, tsm_public
from .blizzard import BlizzardClient, BlizzardError, MissingCredentials
from .characters import Roster
from .money import gold
from .appdata import AppDataError, find_appdata


_OPEN: list = []


def _connect(args):
    """Open the DB; main() closes it (Windows cannot delete an open SQLite file)."""
    conn = store.connect(args.db)
    _OPEN.append(conn)
    return conn


def _num(v) -> str:
    return "-" if v is None else f"{v:,.1f}".rstrip("0").rstrip(".")


def _when(ts) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else "-"


def cmd_archive(args) -> int:
    path = find_appdata(args.appdata)
    if not path.exists():
        print(f"AppData.lua not found at {path}. Pass --appdata or set TSM_APPDATA, "
              f"or use TSM's public files: python -m tsmadv fetch-public", file=sys.stderr)
        return 2
    conn = _connect(args)
    try:
        result = store.archive_file(conn, path)
    except AppDataError as exc:
        print(f"Could not parse {path}: {exc}", file=sys.stderr)
        return 1
    scoring = predict.score_due(conn)
    if args.json:
        print(json.dumps({**result.as_dict(), "scoring": scoring}, indent=2))
        return 0
    if scoring["scored"]:
        print(f"Scored {scoring['scored']} past call(s); see: python -m tsmadv scorecard")
    if not args.quiet or result.added:
        print(f"Archived {len(result.added)} new dataset(s), {result.rows_added:,} rows; "
              f"{len(result.skipped)} already stored.")
        for a in result.added:
            print(f"  + {a['kind']:<28} {a['realm']:<24} {_when(a['download_time'])}  {a['rows']:,} rows")
        if result.raw_rows_pruned:
            print(f"  pruned {result.raw_rows_pruned:,} raw scan rows older than {store.RAW_RETENTION_DAYS} days")
    return 0


def cmd_fetch_public(args) -> int:
    conn = _connect(args)
    try:
        report = tsm_public.fetch(conn, region=args.region, realms=args.realm or None,
                                  include_region=not args.no_region, force=args.force)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    scoring = predict.score_due(conn)
    if args.json:
        print(json.dumps({**report, "scoring": scoring}, indent=2))
        return 0
    for f in report["files"]:
        extra = f", {f['rows']:,} items" if "rows" in f else ""
        print(f"{f['status']:<13} {f['url']}{extra}")
    a = report["archived"]
    if a:
        print(f"Archived {len(a['added'])} new dataset(s), {a['rows_added']:,} rows; {len(a['skipped'])} already stored.")
    if scoring["scored"]:
        print(f"Scored {scoring['scored']} past call(s).")
    print(tsm_public.ATTRIBUTION)
    failed = [f for f in report["files"] if str(f["status"]).startswith("http_")]
    return 1 if failed and len(failed) == len(report["files"]) else 0


def cmd_status(args) -> int:
    conn = _connect(args)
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
    conn = _connect(args)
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
              f"{_num(d.get('sold_per_day')):>8} {_num(d.get('sale_pct')):>6}")
    young = len([d for d in data["days"] if d.get("scans")])
    if young < 7:
        print(f"\nYoung history: {young} day(s) of realm scans; trends need 7+.")
    return 0


def _print_flags(flags) -> None:
    if not flags:
        print("Data quality: clean")
        return
    for f in flags:
        print(f"Flag {f['flag'].upper()}: {f['why']}")


def cmd_trends(args) -> int:
    conn = _connect(args)
    data = trends.scan_trends(conn, realm=args.realm, min_pct=args.min_pct, limit=args.limit,
                              min_price=args.min_price)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    print(f"Movers on {data['realm'] or '(no data)'} ({trends.LOOKBACK_DAYS}-day Theil-Sen slope, >= {args.min_pct}%/week)")
    for key, title in (("rising", "Rising"), ("falling", "Falling")):
        print(f"\n{title}:")
        for e in data[key] or [None]:
            if e is None:
                print("  none")
                continue
            print(f"  {e['item']:<14} {gold(e['price']):>13}  {e['pct_per_week']:+.1f}%/week over {e['days_used']} days")
    for key, title in (("crash", "Supply crashes (listings < 40% of 14-day median, price holding)"),
                       ("flood", "Supply floods (listings > 250% of 14-day median, price falling)")):
        print(f"\n{title}:")
        for e in data[key] or [None]:
            if e is None:
                print("  none")
                continue
            print(f"  {e['item']:<14} listings {e['listings_today']:g} vs {e['listings_14d_median']:g} "
                  f"(x{e['listings_ratio']}), price {gold(e['price_today'])} vs {gold(e['price_14d_median'])}")
    return 0


def cmd_report(args) -> int:
    conn = _connect(args)
    r = trends.item_report(conn, args.item, realm=args.realm)
    if args.json:
        print(json.dumps(r.as_dict(), indent=2))
        return 0
    print(f"{r.item} on {r.realm}")
    if r.latest:
        listed = r.latest['num_auctions'] if r.latest['num_auctions'] is not None else "?"
        print(f"Now: {gold(r.latest['min_buyout'])} lowest, {listed} listed, realm market value "
              f"{gold(r.latest.get('market_value'))}, recent {gold(r.latest.get('market_value_recent'))} "
              f"(scan {_when(r.latest['download_time'])})")
        if items.get(conn, r.item) and items.get(conn, r.item).get("name"):
            print(f"Item: {items.get(conn, r.item)['name']}")
    b = r.baseline
    print(f"14-day values: realm mkt {gold((r.latest or {}).get('market_value'))}, region mkt {gold(b.get('region_market_value'))}")
    print(f"Reference only (60-day / unstated window): realm hist {gold(b.get('realm_historical'))}, "
          f"region sale avg {gold(b.get('region_sale'))}, sold/day {_num(b.get('sold_per_day'))}, sale % {_num(b.get('sale_pct'))}")
    for label, t in (("7-day trend", r.trend_7d), (f"{trends.LOOKBACK_DAYS}-day trend", r.trend_long)):
        print(f"{label}: " + (f"{t['direction']} {t['pct_per_week']:+.1f}%/week ({t['days_used']} days)" if t else "not enough history"))
    s = r.supply
    print("Supply: " + (f"{s['state']}, listings x{s['listings_ratio']} of 14-day median" if s else "not enough history"))
    v = r.volatility
    print("Volatility: " + (f"{v['level']}, daily sd {v['daily_sd_pct']}%, max drawdown {v['max_drawdown_pct']}%" if v else "not enough history"))
    c = r.cycle
    if c and c["reliable"]:
        print(f"Weekly cycle: cheapest {c['cheapest_day']}, dearest {c['dearest_day']}, spread {c['spread_pct']}% "
              f"(held {c['weeks_holding']}/{c['weeks_checked']} weeks)")
    elif c:
        print("Weekly cycle: no consistent weekday pattern")
    else:
        print("Weekly cycle: not enough history (needs 21 days)")
    d = r.demand
    print("Region demand: " + (f"{d['state']}, sold/day {d['sold_per_day_7d']:g} (7d) vs {d['sold_per_day_long']:g} ({trends.LOOKBACK_DAYS}d)" if d else "not enough history"))
    _print_flags(r.flags)
    print(tsm_public.ATTRIBUTION)
    return 0


def cmd_cycles(args) -> int:
    conn = _connect(args)
    r = trends.item_report(conn, args.item, realm=args.realm)
    if args.json:
        print(json.dumps(r.cycle, indent=2))
        return 0
    if not r.cycle:
        print(f"No weekly cycle for {r.item} yet: needs 21 days of history.")
        return 0
    c = r.cycle
    print(f"{r.item}: median price by weekday, % of that week's median")
    for day, pct in c["profile_pct"].items():
        bar = "#" * max(0, int((pct - 80) / 2))
        print(f"  {day}  {pct:6.1f}%  {bar}")
    print(f"Pattern held in {c['weeks_holding']} of the last {c['weeks_checked']} weeks: "
          f"{'reliable' if c['reliable'] else 'not reliable yet'}")
    return 0


def cmd_chars(args) -> int:
    if args.action not in ("list", "profile") and not args.name:
        print(f"chars {args.action} needs a character name", file=sys.stderr)
        return 2
    roster = Roster.load(args.chars)
    changed = True
    try:
        if args.action == "add":
            roster.add(args.name, args.prof or [], realm=args.realm, faction=args.faction)
        elif args.action == "profs":
            roster.set_professions(args.name, args.prof or [])
        elif args.action in ("on", "off", "toggle"):
            roster.toggle(args.name, {"on": True, "off": False, "toggle": None}[args.action])
        elif args.action == "remove":
            roster.remove(args.name)
        elif args.action == "profile":
            for kv in args.set or []:
                key, _, value = kv.partition("=")
                if key not in roster.profile:
                    raise ValueError(f"unknown profile key {key!r}; known: {', '.join(roster.profile)}")
                roster.profile[key] = None if value.lower() in ("", "none", "null") else int(value)
            changed = bool(args.set)
        else:
            changed = False
    except (KeyError, ValueError) as exc:
        print(str(exc).strip("'\""), file=sys.stderr)
        return 2
    if changed:
        roster.save()
    if args.json:
        print(json.dumps({"characters": [c.__dict__ for c in roster.characters], "profile": roster.profile,
                          "active_professions": roster.active_professions()}, indent=2))
        return 0
    if not roster.characters:
        print("No characters yet. Add one: python -m tsmadv chars add Name --prof Alchemy --prof Herbalism")
    for c in roster.characters:
        state = "ON " if c.enabled else "off"
        print(f"[{state}] {c.name:<14} {c.realm}-{c.faction:<10} {', '.join(c.professions) or '-'}")
    print("Profile: " + ", ".join(f"{k}={v}" for k, v in roster.profile.items()))
    return 0


def cmd_items(args) -> int:
    conn = _connect(args)
    items.ensure_schema(conn)
    if args.action == "fetch":
        todo = [items.normalize_item(args.item)] if args.item else items.needing_fetch(conn, limit=args.limit)
        if not todo:
            print("Item cache is up to date.")
            return 0
        try:
            client = BlizzardClient.from_env()
        except MissingCredentials as exc:
            print(exc, file=sys.stderr)
            return 2
        print(f"Fetching {len(todo)} item(s) from the Blizzard API...", file=sys.stderr)
        try:
            result = items.fetch(conn, client, todo,
                                 progress=lambda n, t: print(f"  {n}/{t}", file=sys.stderr))
        except BlizzardError as exc:
            print(f"Blizzard API: {exc}", file=sys.stderr)
            return 1
        purged = items.purge_expired(conn)
        conn.commit()
        result["purged_expired"] = purged
        print(json.dumps(result, indent=2) if args.json else
              f"Fetched {result['fetched']}, unknown to Blizzard {result['unknown']}, "
              f"namespace {result['namespace']}, errors {len(result['errors'])}")
        for e in result["errors"]:
            print(f"  {e}", file=sys.stderr)
        return 0
    if args.action == "show":
        if not args.item:
            print("items show needs an item", file=sys.stderr)
            return 2
        row = items.get(conn, args.item)
        print(json.dumps(row, indent=2) if args.json or row else f"{args.item} is not cached; run items fetch {args.item}")
        return 0
    if args.action == "set":
        if not args.item or not args.category:
            print("items set needs an item and --category", file=sys.stderr)
            return 2
        row = items.get(conn, args.item) or {"item": items.normalize_item(args.item)}
        row.update({"category": args.category, "source": "manual", "fetched_at": int(time.time())})
        if args.name:
            row["name"] = args.name
        items.save(conn, row)
        conn.commit()
        print(f"{row['item']} -> {args.category}")
        return 0
    # new
    rows = items.new_items(conn, days=args.days)
    first = conn.execute("SELECT MIN(download_time) AS t FROM snapshot WHERE target = 'realm_scan'").fetchone()["t"]
    young = first is None or first > time.time() - args.days * 86400
    if args.json:
        print(json.dumps({"archive_younger_than_window": young, "items": rows}, indent=2))
        return 0
    if young:
        print(f"Note: the archive is younger than {args.days} days, so everything looks new.")
    print(f"{len(rows)} item(s) first seen on the AH in the last {args.days} days")
    for r in rows[:args.limit or 50]:
        print(f"  {r['item']:<14} {_when(r['first_seen'])}  {r.get('name') or '?'}  [{r.get('category') or '?'}]")
    return 0


def cmd_event(args) -> int:
    conn = _connect(args)
    if args.action == "add":
        if not (args.date and args.kind and args.title):
            print("event add needs --date YYYY-MM-DD --kind KIND --title TEXT", file=sys.stderr)
            return 2
        try:
            eid = events.add(conn, args.date, args.kind, args.title, args.tag or [], ends_on=args.ends,
                             certainty=args.certainty, source_url=args.source, notes=args.notes)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        print(f"Added event {eid}" if eid else "Already in the calendar")
        return 0
    if args.action == "remove":
        print("Removed" if events.remove(conn, int(args.id)) else f"No event {args.id}")
        return 0
    if args.action == "seed":
        print(f"Added {events.seed(conn)} event(s) from events.seed.json")
        return 0
    since = None if args.all else datetime.now(timezone.utc).date().isoformat()
    rows = events.list_events(conn, since=since)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("No events. Load the starter calendar: python -m tsmadv event seed")
    for e in rows:
        print(f"[{e['id']:>3}] {e['starts_on']}  {e['certainty']:<9} {e['kind']:<17} {e['title']}")
        print(f"       tags: {', '.join(e['tags'])}" + (f"  source: {e['source_url']}" if e['source_url'] else ""))
    return 0


def cmd_outlook(args) -> int:
    conn = _connect(args)
    rules = events.load_rules()
    found = events.impacts(conn, horizon_days=args.horizon, rules=rules)
    roster = Roster.load(args.chars)
    mine = events.profession_categories(list(roster.active_professions()), rules)
    if args.json:
        print(json.dumps({"impacts": found, "your_categories": mine}, indent=2))
        return 0
    if not found:
        print(f"No event rules active or starting in the next {args.horizon} days. Seed or add events first.")
    for f in found:
        when = f"in {f['days_until']} days" if f["days_until"] > 0 else f"{-f['days_until']} days ago"
        print(f"{f['event']} ({f['starts_on']}, {when}, {f['certainty']})")
        print(f"  rule {f['tag']}: {f['phase']}, weight {f['weight']}")
        cats = [c + (" *" if c in mine else "") for c in f["categories"]]
        print(f"  moves: {', '.join(cats)}")
    if mine:
        print("\n* = your enabled characters craft, gather or use it")
    return 0


def _format_call(c) -> list[str]:
    name = f" {c.name}" if c.name else ""
    head = f"{c.action.upper():<4} {c.item}{name} [{c.category or '?'}]"
    lines = [head]
    if c.action == "buy":
        exp = c.expected_return_pct
        lines.append(f"     buy at or under {gold(c.entry_price)}, sell around {gold(c.target_price)} within "
                     f"{c.horizon_days} day(s)" + (f", about {exp:+.0f}% after the 5% AH cut" if exp is not None else ""))
        if c.sold_per_day is not None:
            rate = f", sale rate {c.sale_rate:.0%}" if c.sale_rate is not None else ""
            lines.append(f"     region sells {c.sold_per_day:g} a day{rate}")
        if c.max_spend:
            lines.append(f"     spend at most {gold(c.max_spend)} (10% of your budget)")
    elif c.action == "post":
        lines.append(f"     post now at about {gold(c.entry_price)}")
    lines.append(f"     confidence {c.confidence} ({c.probability:.0%}), {c.strategy}")
    for e in c.evidence:
        against = e["direction"] in ("up", "down") and e["direction"] != c.direction
        lines.append(f"     {'x' if against else '-'} {e['text']}" + ("  (against)" if against else ""))
    for f in c.flags:
        lines.append(f"     ! {f['flag']}: {f['why']}")
    return lines


def cmd_predict(args) -> int:
    conn = _connect(args)
    roster = Roster.load(args.chars)
    res = predict.predict(conn, realm=args.realm, min_price=args.min_price, limit=args.limit,
                          log=not args.no_log, roster=roster,
                          categories=set(args.category) if args.category else None, mine_only=args.mine)
    if args.json:
        print(json.dumps({k: ([c.as_dict() for c in v] if isinstance(v, list) else v) for k, v in res.items()},
                         indent=2))
        return 0
    for key, title in (("flip", "Quick flips (buy now, relist in 1-2 days)"),
                       ("stockpile", "Stock up (sell into coming demand)"),
                       ("sell", "Post now")):
        print(f"\n== {title}")
        if not res[key]:
            print("   none")
        for c in res[key]:
            print("\n".join(_format_call(c)))
    if not args.no_log:
        print("\nThese calls are logged and will be scored when their time is up.")
    print(tsm_public.ATTRIBUTION)
    return 0


def cmd_advise(args) -> int:
    conn = _connect(args)
    predict.ensure_schema(conn)
    call = predict.build_call(conn, args.item, realm=args.realm, roster=Roster.load(args.chars))
    if not args.no_log and call.action in ("buy", "post"):
        predict.log_call(conn, call)
    if args.json:
        print(json.dumps(call.as_dict(), indent=2))
        return 0
    print("\n".join(_format_call(call)))
    return 0


def cmd_score(args) -> int:
    conn = _connect(args)
    res = predict.score_due(conn)
    print(json.dumps(res, indent=2) if args.json else
          f"Scored {res['scored']}, waiting for price data {res['waiting_for_data']}, unscorable {res['unscorable']}")
    return 0


def cmd_scorecard(args) -> int:
    conn = _connect(args)
    predict.score_due(conn)
    card = predict.scorecard(conn)
    if args.json:
        print(json.dumps(card, indent=2))
        return 0
    print(f"Open calls waiting for their horizon: {card['open_calls']}")
    for key, title in (("by_confidence", "By confidence"), ("by_strategy", "By strategy"), ("by_rule", "By event rule")):
        print(f"\n{title}:")
        if not card[key]:
            print("  nothing scored yet")
        for r in card[key]:
            ret = f", mean return {r['mean_return_pct']}%" if r["mean_return_pct"] is not None else ""
            print(f"  {str(r['key']):<18} {r['calls']:>4} calls, hit {r['hit_rate']}% (claimed {r['stated_pct']:.0f}%), "
                  f"Brier {r['brier']}{ret}")
    if card["by_signal"]:
        print("\nBy signal: " + ", ".join(f"{s['key']} {s['hit_rate']}% of {s['calls']}" for s in card["by_signal"]))
    for w in card["warnings"]:
        print(f"WARNING: {w}")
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

    p = sub.add_parser("fetch-public", parents=[common], help="archive TSM's free public price files (no PC needed)")
    p.add_argument("--region", default=tsm_public.DEFAULT_REGION, choices=["us", "eu"])
    p.add_argument("--realm", action="append", help="realm slug, e.g. roleplay-pvp-alliance (repeatable)")
    p.add_argument("--no-region", action="store_true", help="skip the daily region file")
    p.add_argument("--force", action="store_true", help="ignore the once-an-hour guard (the server still answers 304 if unchanged)")
    p.set_defaults(func=cmd_fetch_public)

    p = sub.add_parser("archive-status", parents=[common], help="what the archive holds and how fresh it is")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("history", parents=[common], help="daily history for one item")
    p.add_argument("item", help="item id or TSM item string, e.g. 2589 or i:2589")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--realm", help="only this realm, e.g. 'Roleplay PvP-Alliance'")
    p.add_argument("--scans", type=int, metavar="HOURS", help="show raw scans for the last HOURS instead")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("trends", parents=[common], help="rising, falling, supply crashes and floods")
    p.add_argument("--realm")
    p.add_argument("--min-pct", type=float, default=trends.TREND_FLAG_PCT_PER_WEEK)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--min-price", type=int, default=0, help="ignore items cheaper than this (copper)")
    p.set_defaults(func=cmd_trends)

    for name, func, help_text in (("report", cmd_report, "all signals and flags for one item"),
                                  ("cycles", cmd_cycles, "weekday price pattern for one item")):
        p = sub.add_parser(name, parents=[common], help=help_text)
        p.add_argument("item")
        p.add_argument("--realm")
        p.set_defaults(func=func)

    p = sub.add_parser("chars", parents=[common], help="characters, professions and on/off toggles")
    p.add_argument("action", nargs="?", default="list",
                   choices=["list", "add", "profs", "on", "off", "toggle", "remove", "profile"])
    p.add_argument("name", nargs="?")
    p.add_argument("--prof", action="append", help="profession (repeat for several)")
    p.add_argument("--realm")
    p.add_argument("--faction")
    p.add_argument("--set", action="append", metavar="KEY=VALUE",
                   help="profile setting, e.g. max_hold_days=14 gold_budget=5000")
    p.add_argument("--chars", help="characters file (default: characters.json beside the code)")
    p.set_defaults(func=cmd_chars)

    p = sub.add_parser("items", parents=[common], help="item names and categories (Blizzard API cache)")
    p.add_argument("action", choices=["fetch", "show", "new", "set"])
    p.add_argument("item", nargs="?")
    p.add_argument("--limit", type=int, help="fetch: at most this many; new: show this many")
    p.add_argument("--days", type=int, default=7, help="new: first seen within this many days")
    p.add_argument("--category", help="set: category to force, e.g. flask")
    p.add_argument("--name", help="set: item name")
    p.set_defaults(func=cmd_items)

    p = sub.add_parser("event", parents=[common], help="curated event calendar")
    p.add_argument("action", nargs="?", default="list", choices=["list", "add", "remove", "seed"])
    p.add_argument("id", nargs="?", help="remove: event id")
    p.add_argument("--date", help="start date YYYY-MM-DD")
    p.add_argument("--ends", help="end date YYYY-MM-DD")
    p.add_argument("--kind", help="new_raid, new_dungeon, new_phase, new_zone, profession_change, pvp_season, holiday ...")
    p.add_argument("--title")
    p.add_argument("--tag", action="append", help="extra rule tag (repeatable)")
    p.add_argument("--certainty", default="announced", choices=list(events.CERTAINTY))
    p.add_argument("--source", help="link to where this was announced")
    p.add_argument("--notes")
    p.add_argument("--all", action="store_true", help="list: include past events")
    p.set_defaults(func=cmd_event)

    p = sub.add_parser("outlook", parents=[common], help="categories that upcoming events will move")
    p.add_argument("--horizon", type=int, default=60)
    p.add_argument("--chars")
    p.set_defaults(func=cmd_outlook)

    p = sub.add_parser("predict", parents=[common], help="best flips, stockpiles and sells right now")
    p.add_argument("--realm")
    p.add_argument("--limit", type=int, default=10, help="calls per group")
    p.add_argument("--min-price", type=int, default=10000, help="ignore items under this many copper (default 1g)")
    p.add_argument("--category", action="append", help="only these categories, e.g. flask")
    p.add_argument("--mine", action="store_true", help="only categories your enabled characters craft or gather")
    p.add_argument("--no-log", action="store_true", help="do not record these calls")
    p.add_argument("--chars")
    p.set_defaults(func=cmd_predict)

    p = sub.add_parser("advise", parents=[common], help="buy / post / hold / skip for one item, with evidence")
    p.add_argument("item")
    p.add_argument("--realm")
    p.add_argument("--no-log", action="store_true")
    p.add_argument("--chars")
    p.set_defaults(func=cmd_advise)

    p = sub.add_parser("score", parents=[common], help="score calls whose horizon has passed")
    p.set_defaults(func=cmd_score)
    p = sub.add_parser("scorecard", parents=[common], help="how past calls did")
    p.set_defaults(func=cmd_scorecard)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    finally:
        while _OPEN:
            _OPEN.pop().close()
