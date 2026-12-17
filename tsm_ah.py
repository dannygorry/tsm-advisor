"""Read TradeSkillMaster's desktop-app data for WoW and answer auction-house questions.

Data source: the TSM_AppHelper AppData.lua that the TSM desktop app writes. Nothing is
scraped and nothing is sent anywhere, except optional item-name lookups on Wowhead.

Usage:
  python tsm_ah.py status
  python tsm_ah.py flips   [--max-pct 70] [--min-sold 1] [--min-profit 1g] [--limit 25]
  python tsm_ah.py post    <itemId|name> [...]
  python tsm_ah.py item    <itemId|name> [...]
  python tsm_ah.py gaps    [--min-sold 2] [--max-auctions 2] [--limit 25]
  python tsm_ah.py movers  [--limit 25]
Add --json to any command for machine-readable output.

Market framework (tsmadv package beside this script; every command first archives
any new AppData.lua datasets into market.db):
  python tsm_ah.py predict [--mine] [--category flask] [--limit 10]   flips, stock-ups, posts
  python tsm_ah.py advise  <itemId>          buy / post / hold / skip with evidence
  python tsm_ah.py report  <itemId>          trends, supply, cycles, demand, data-quality flags
  python tsm_ah.py history <itemId> | cycles <itemId> | trends
  python tsm_ah.py archive | archive-status | fetch-public
  python tsm_ah.py chars ... | items ... | event ... | outlook
  python tsm_ah.py score | scorecard
Run `python -m tsmadv --help` for every option.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

WOW_ROOT = Path(os.environ.get("WOW_ROOT", r"E:\World of Warcraft\World of Warcraft"))
FLAVOR = os.environ.get("WOW_FLAVOR", "_forever_")
APPDATA = WOW_ROOT / FLAVOR / "Interface" / "AddOns" / "TradeSkillMaster_AppHelper" / "AppData.lua"
NAME_CACHE = Path(__file__).with_name("item_names.json")
AH_CUT = 0.05  # faction AH cut; neutral house is 0.15

LINE_RE = re.compile(r'LoadData\("(\w+)","([^"]+)",\[\[return \{downloadTime=(\d+),fields=\{([^}]*)\},data=\{(.*)\}\}\]\]\)')
ROW_RE = re.compile(r"\{([^{}]*)\}")

# Stored as fixed-point integers by TSM.
SCALE = {"regionSoldPerDay": 1000, "regionSalePercent": 1000}  # sale rate raw max is 1000 = 100%


def parse_appdata(path=APPDATA):
    if not path.exists():
        sys.exit(f"TSM data not found: {path}\nOpen the TSM desktop app and let it sync.")
    sets = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = LINE_RE.search(line)
        if not m:
            continue
        kind, realm, ts, fields, data = m.groups()
        fields = [f.strip('"') for f in fields.split(",")]
        rows = {}
        for r in ROW_RE.finditer(data):
            parts = r.group(1).split(",")
            if len(parts) != len(fields):
                continue
            item = parts[0].strip('"')
            vals = {}
            for f, v in zip(fields[1:], parts[1:]):
                n = int(v, 32)
                vals[f] = n / SCALE[f] if f in SCALE else n
            rows[item] = vals
        sets[kind] = {"realm": realm, "time": int(ts), "rows": rows}
    return sets


def build_items(sets):
    """Merge every dataset into one dict per item."""
    items = {}
    for kind, s in sets.items():
        for item, vals in s["rows"].items():
            items.setdefault(item, {"item": item}).update(vals)
    return items


def item_id(item_string):
    m = re.match(r"(?:i:)?(\d+)", item_string)
    return int(m.group(1)) if m else None


# ---------- item names (Wowhead tooltip API, cached) ----------
_names = None


def _load_names():
    global _names
    if _names is None:
        _names = json.loads(NAME_CACHE.read_text()) if NAME_CACHE.exists() else {}
    return _names


def name_of(item, fetch=True):
    names = _load_names()
    iid = item_id(item)
    key = str(iid)
    if key in names:
        return names[key]
    if not fetch or iid is None:
        return f"item:{iid}"
    try:
        req = urllib.request.Request(f"https://nether.wowhead.com/tooltip/item/{iid}",
                                     headers={"User-Agent": "tsm-advisor"})
        with urllib.request.urlopen(req, timeout=8) as r:
            names[key] = json.load(r).get("name") or f"item:{iid}"
    except Exception:
        return f"item:{iid}"
    NAME_CACHE.write_text(json.dumps(names, indent=0))
    return names[key]


def find_items(items, query):
    if query.isdigit():
        return [i for i in items if item_id(i) == int(query)]
    q = query.lower()
    hits = [k for k, v in _load_names().items() if q in v.lower()]
    return [i for i in items if str(item_id(i)) in hits]


# ---------- formatting ----------
def g(copper):
    if copper is None:
        return "-"
    copper = int(round(copper))
    gold, rem = divmod(copper, 10000)
    silver, cop = divmod(rem, 100)
    if gold:
        return f"{gold:,}g{silver:02d}s"
    if silver:
        return f"{silver}s{cop:02d}c"
    return f"{cop}c"


def parse_money(s):
    m = re.fullmatch(r"(?:(\d+)g)?(?:(\d+)s)?(?:(\d+)c)?", s.strip())
    if not m or not any(m.groups()):
        return int(s)
    gg, ss, cc = (int(x or 0) for x in m.groups())
    return gg * 10000 + ss * 100 + cc


def ref_value(v):
    """Best estimate of what an item is worth on this realm."""
    return v.get("marketValue") or v.get("historical") or v.get("regionMarketValue")


def table(rows, cols):
    widths = [max(len(c), *(len(str(r[i])) for r in rows)) if rows else len(c) for i, c in enumerate(cols)]
    print("  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    for r in rows:
        print("  ".join(str(x).ljust(w) for x, w in zip(r, widths)))


# ---------- commands ----------
def cmd_status(sets, items, a):
    out = {k: {"realm": s["realm"], "rows": len(s["rows"]),
               "age_hours": round((time.time() - s["time"]) / 3600, 1)} for k, s in sets.items()}
    if a.json:
        print(json.dumps(out, indent=1)); return
    for k, v in out.items():
        print(f"{k:36} {v['realm']:24} {v['rows']:>6} items  {v['age_hours']}h old")


def cmd_flips(sets, items, a):
    min_profit = parse_money(a.min_profit)
    res = []
    for it, v in items.items():
        mb, ref = v.get("minBuyout"), ref_value(v)
        sold = v.get("regionSoldPerDay", 0)
        if not mb or not ref or sold < a.min_sold:
            continue
        pct = mb / ref * 100
        profit = ref * (1 - AH_CUT) - mb
        if pct <= a.max_pct and profit >= min_profit:
            res.append({"item": it, "minBuyout": mb, "value": ref, "pct": pct, "profit": profit,
                        "soldPerDay": sold, "saleRate": v.get("regionSalePercent"),
                        "auctions": v.get("numAuctions")})
    res.sort(key=lambda r: r["profit"] * min(r["soldPerDay"], 10) * (r["saleRate"] or 0.05), reverse=True)
    res = res[:a.limit]
    for r in res:
        r["name"] = name_of(r["item"], not a.no_names)
    if a.json:
        print(json.dumps(res, indent=1)); return
    table([[r["name"][:38], g(r["minBuyout"]), g(r["value"]), f"{r['pct']:.0f}%", g(r["profit"]),
            f"{r['soldPerDay']:.1f}", f"{(r['saleRate'] or 0)*100:.1f}%", r["auctions"]] for r in res],
          ["item", "buy at", "worth", "%", "profit/unit", "sold/day", "sale%", "listed"])


def cmd_item(sets, items, a):
    out = []
    for q in a.query:
        for it in find_items(items, q):
            v = dict(items[it]); v["name"] = name_of(it, not a.no_names); out.append(v)
    if a.json:
        print(json.dumps(out, indent=1)); return
    for v in out:
        print(f"\n{v['name']} ({v['item']})")
        for k in ("minBuyout", "marketValue", "marketValueRecent", "historical", "regionMarketValue",
                  "regionHistorical", "regionSale"):
            if k in v:
                print(f"  {k:18} {g(v[k])}")
        for k in ("numAuctions", "regionSoldPerDay"):
            if k in v:
                print(f"  {k:18} {v[k]}")
        if "regionSalePercent" in v:
            print(f"  {'regionSalePercent':18} {v['regionSalePercent']*100:.1f}%")


def cmd_post(sets, items, a):
    out = []
    for q in a.query:
        for it in find_items(items, q):
            v = items[it]; ref = ref_value(v); mb = v.get("minBuyout")
            if not ref:
                continue
            floor = ref * 0.8
            if mb and mb >= floor:
                price, why = mb - 1, "undercut current lowest by 1c"
            elif mb:
                price, why = ref, f"lowest ({g(mb)}) is under 80% of value: skip undercutting, post at value or wait"
            else:
                price, why = ref * 1.3, "none listed: post above value"
            out.append({"item": it, "name": name_of(it, not a.no_names), "post": price, "floor": floor,
                        "net": price * (1 - AH_CUT), "reason": why, "listed": v.get("numAuctions"),
                        "soldPerDay": v.get("regionSoldPerDay")})
    if a.json:
        print(json.dumps(out, indent=1)); return
    for r in out:
        print(f"{r['name']}: post {g(r['post'])} (net {g(r['net'])}), floor {g(r['floor'])}; {r['reason']}; "
              f"{r['listed']} listed, {r['soldPerDay']} sold/day")


def cmd_gaps(sets, items, a):
    """Items that sell steadily region-wide but have few or no listings here."""
    res = []
    for it, v in items.items():
        sold = v.get("regionSoldPerDay", 0); n = v.get("numAuctions") or 0
        val = v.get("regionMarketValue") or ref_value(v)
        if sold >= a.min_sold and n <= a.max_auctions and val:
            res.append({"item": it, "listed": n, "soldPerDay": sold, "value": val,
                        "saleRate": v.get("regionSalePercent"), "dailyGold": sold * val})
    res.sort(key=lambda r: r["dailyGold"] * (r["saleRate"] or 0.05), reverse=True)
    res = res[:a.limit]
    for r in res:
        r["name"] = name_of(r["item"], not a.no_names)
    if a.json:
        print(json.dumps(res, indent=1)); return
    table([[r["name"][:38], r["listed"], f"{r['soldPerDay']:.1f}", g(r["value"]),
            f"{(r['saleRate'] or 0)*100:.1f}%"] for r in res],
          ["item", "listed here", "region sold/day", "region value", "sale%"])


def cmd_movers(sets, items, a):
    """Realm price now vs its own history: what is spiking or crashing."""
    res = []
    for it, v in items.items():
        now, hist = v.get("marketValueRecent") or v.get("marketValue"), v.get("historical")
        if now and hist and v.get("regionSoldPerDay", 0) >= 1 and hist >= 10000:
            res.append({"item": it, "now": now, "historical": hist, "change": (now - hist) / hist * 100,
                        "soldPerDay": v.get("regionSoldPerDay")})
    res.sort(key=lambda r: abs(r["change"]), reverse=True)
    res = res[:a.limit]
    for r in res:
        r["name"] = name_of(r["item"], not a.no_names)
    if a.json:
        print(json.dumps(res, indent=1)); return
    table([[r["name"][:38], g(r["now"]), g(r["historical"]), f"{r['change']:+.0f}%", f"{r['soldPerDay']:.1f}"]
           for r in res], ["item", "now", "historical", "change", "sold/day"])


# ---------- market framework (tsmadv) ----------
FRAMEWORK_COMMANDS = {
    "archive", "fetch-public", "archive-status", "history", "trends", "report", "cycles", "chars",
    "items", "event", "outlook", "predict", "advise", "score", "scorecard",
}


def auto_archive(quiet=True):
    """Store any new TSM datasets before answering, so no sync is lost. Never blocks a command."""
    if not APPDATA.exists():
        return
    try:
        from tsmadv import predict, store
        conn = store.connect()
        try:
            result = store.archive_file(conn, APPDATA)
            predict.score_due(conn)
        finally:
            conn.close()
        if result.added and not quiet:
            print(f"(archived {len(result.added)} new TSM dataset(s))", file=sys.stderr)
    except Exception as exc:  # the archive must never break the advisor
        print(f"(archive skipped: {exc})", file=sys.stderr)


def run_framework(argv):
    from tsmadv.cli import main as framework_main
    # tsm_ah.py takes --json before the command; tsmadv takes it after.
    flags = [a for a in argv if a in ("--json",)]
    rest = [a for a in argv if a not in ("--json", "--no-names")]
    cmd = next(a for a in rest if not a.startswith("-"))
    if cmd not in ("archive", "fetch-public"):
        auto_archive(quiet=False)
    os.environ.setdefault("TSM_APPDATA", str(APPDATA))
    return framework_main(rest + flags)


def main():
    argv = sys.argv[1:]
    cmd = next((a for a in argv if not a.startswith("-")), None)
    if cmd in FRAMEWORK_COMMANDS:
        sys.exit(run_framework(argv))
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-names", action="store_true", help="skip Wowhead name lookups")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    f = sub.add_parser("flips")
    f.add_argument("--max-pct", type=float, default=70)
    f.add_argument("--min-sold", type=float, default=1)
    f.add_argument("--min-profit", default="1g")
    f.add_argument("--limit", type=int, default=25)
    for name in ("item", "post"):
        sp = sub.add_parser(name); sp.add_argument("query", nargs="+")
    gp = sub.add_parser("gaps")
    gp.add_argument("--min-sold", type=float, default=2)
    gp.add_argument("--max-auctions", type=int, default=2)
    gp.add_argument("--limit", type=int, default=25)
    mp = sub.add_parser("movers"); mp.add_argument("--limit", type=int, default=25)
    a = p.parse_args()
    auto_archive()
    sets = parse_appdata()
    items = build_items(sets)
    {"status": cmd_status, "flips": cmd_flips, "item": cmd_item, "post": cmd_post,
     "gaps": cmd_gaps, "movers": cmd_movers}[a.cmd](sets, items, a)


if __name__ == "__main__":
    main()
