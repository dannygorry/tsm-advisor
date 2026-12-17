import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from tsmadv import appdata, store
from tsmadv.cli import gold, main

FIXTURES = Path(__file__).parent / "fixtures"
SYNC1 = FIXTURES / "AppData_sync1.lua"
SYNC2 = FIXTURES / "AppData_sync2.lua"
NOW = 1765908000  # 2025-12-16 18:00 UTC, an hour after sync 2


class ParserTests(unittest.TestCase):
    def test_reads_every_auction_dataset(self):
        datasets = appdata.parse_file(SYNC1)
        kinds = [d.kind for d in datasets]
        self.assertEqual(kinds, [
            "NON_COMMODITY_DATA", "NON_COMMODITY_SCAN_STAT", "NON_COMMODITY_HISTORICAL",
            "REGION_STAT", "REGION_HISTORICAL", "REGION_SALE", "COMMODITY_HISTORICAL",
        ])
        scan = datasets[0]
        self.assertEqual(scan.realm, "Roleplay PvP-Alliance")
        self.assertEqual(scan.download_time, 1765900800)
        self.assertEqual(scan.rows[0], {"itemString": "i:2589", "minBuyout": 95,
                                        "numAuctions": 40, "marketValueRecent": 110})

    def test_bare_item_ids_are_normalized(self):
        scan = appdata.parse_file(SYNC1)[0]
        self.assertIn("i:13463", [r["itemString"] for r in scan.rows])

    def test_lua_syntax_variants(self):
        # Bare data values are base 32, as TSM writes them; quoted strings and [n]= keys also parse.
        text = ('LoadData("X","R",[=[return {downloadTime=5,fields={"itemString","v"},'
                'data={{1,-3},{"i:2",1.5};{3,10},{[1]="i:4",[2]=V}}, note="a\\"b\\n" -- c\n}]=])')
        ds = appdata.parse_text(text)[0]
        self.assertEqual([r["v"] for r in ds.rows], [-3, 1.5, 32, 31])
        self.assertEqual([r["itemString"] for r in ds.rows], ["i:1", "i:2", "i:3", "i:4"])
        self.assertEqual(ds.extra["note"], 'a"b\n')

    def test_real_region_sale_row(self):
        # Arcane Crystal as found in Daniel's AppData.lua on 2026-12-17.
        text = ('LoadData("AUCTIONDB_REGION_SALE","Forever-US",[[return {downloadTime=1765900000,'
                'fields={"itemString","regionSale","regionSoldPerDay","regionSalePercent"},'
                'data={{12363,3I88,5M0J,O7}}}]])')
        row = appdata.parse_text(text)[0].rows[0]
        self.assertEqual(row["itemString"], "i:12363")
        self.assertEqual(row["regionSale"], 117000)
        self.assertAlmostEqual(row["regionSoldPerDay"], 186.387)
        self.assertAlmostEqual(row["regionSalePercent"], 77.5)

    def test_truncated_block_is_ignored(self):
        # TSM may be mid-write: an unterminated block simply isn't matched.
        text = SYNC1.read_text().splitlines()
        cut = "\n".join(text[:2] + [text[2][:80]])
        self.assertEqual([d.kind for d in appdata.parse_text(cut)], ["NON_COMMODITY_DATA"])

    def test_find_appdata_env(self):
        import os
        old = os.environ.get("TSM_APPDATA")
        os.environ["TSM_APPDATA"] = "/x/AppData.lua"
        try:
            self.assertEqual(appdata.find_appdata(), Path("/x/AppData.lua"))
        finally:
            if old is None:
                del os.environ["TSM_APPDATA"]
            else:
                os.environ["TSM_APPDATA"] = old


    def test_default_folder_per_platform(self):
        from unittest import mock
        with mock.patch.object(appdata.sys, "platform", "darwin"):
            self.assertEqual(appdata.default_wow_folder(), appdata.MAC_WOW_FOLDER)
        with mock.patch.object(appdata.sys, "platform", "win32"):
            self.assertEqual(appdata.default_wow_folder(), appdata.WINDOWS_WOW_FOLDER)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "market.db"
        self.conn = store.connect(self.db)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_dedupes_on_download_time_per_dataset(self):
        first = store.archive_file(self.conn, SYNC1, now=NOW)
        self.assertEqual(len(first.added), 7)
        again = store.archive_file(self.conn, SYNC1, now=NOW)
        self.assertEqual(len(again.added), 0)
        self.assertEqual(len(again.skipped), 7)
        second = store.archive_file(self.conn, SYNC2, now=NOW)
        # Only the two hourly realm datasets changed.
        self.assertEqual(sorted(a["kind"] for a in second.added),
                         ["NON_COMMODITY_DATA", "NON_COMMODITY_SCAN_STAT"])
        n = self.conn.execute("SELECT COUNT(*) FROM snapshot").fetchone()[0]
        self.assertEqual(n, 9)

    def test_routes_fields_to_tables(self):
        store.archive_file(self.conn, SYNC1, now=NOW)
        iid = store.item_id(self.conn, 2589)
        scan = self.conn.execute("SELECT * FROM realm_scan r JOIN snapshot s ON s.id=r.snapshot_id "
                                 "WHERE item_id=? AND s.kind='NON_COMMODITY_DATA'", (iid,)).fetchone()
        self.assertEqual((scan["min_buyout"], scan["num_auctions"], scan["market_value_recent"]), (95, 40, 110))
        region = self.conn.execute("SELECT * FROM region_daily r JOIN snapshot s ON s.id=r.snapshot_id "
                                   "WHERE item_id=? AND s.kind='REGION_SALE'", (iid,)).fetchone()
        self.assertEqual((region["region_sale"], region["sold_per_day"], region["sale_pct"]), (98, 1520, 42))
        hist = self.conn.execute("SELECT historical FROM realm_hist WHERE item_id=?", (iid,)).fetchone()
        self.assertEqual(hist[0], 105)

    def test_daily_rollup(self):
        store.archive_file(self.conn, SYNC1, now=NOW)
        store.archive_file(self.conn, SYNC2, now=NOW)
        iid = store.item_id(self.conn, "i:13444")
        row = self.conn.execute("SELECT * FROM realm_daily WHERE item_id=?", (iid,)).fetchone()
        self.assertEqual(row["day"], "2025-12-16")
        self.assertEqual(row["scans"], 2)
        self.assertEqual((row["min_price"], row["max_price"], row["median_price"]), (48000, 51000, 49500))
        self.assertEqual((row["min_listings"], row["max_listings"]), (2, 6))

    def test_zero_listings_has_no_price(self):
        store.archive_file(self.conn, SYNC1, now=NOW)
        iid = store.item_id(self.conn, 4338)
        row = self.conn.execute("SELECT * FROM realm_daily WHERE item_id=?", (iid,)).fetchone()
        self.assertEqual(row["min_listings"], 0)
        self.assertEqual(row["median_price"], 310)  # TSM still reports its last seen buyout

    def test_retention_keeps_rollup(self):
        store.archive_file(self.conn, SYNC1, now=NOW)
        later = NOW + 91 * 86400
        result = store.ingest(self.conn, [], now=later)
        self.assertGreater(result.raw_rows_pruned, 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM realm_scan").fetchone()[0], 0)
        self.assertGreater(self.conn.execute("SELECT COUNT(*) FROM realm_daily").fetchone()[0], 0)

    def test_late_sync_does_not_shrink_pruned_day(self):
        # Sync 1 is archived, its raw rows age out, then sync 2 of the same day arrives.
        late = NOW + 92 * 86400
        store.archive_file(self.conn, SYNC1, now=NOW)
        store.ingest(self.conn, [], now=late)
        store.archive_file(self.conn, SYNC2, now=late)
        iid = store.item_id(self.conn, "i:13444")
        row = self.conn.execute("SELECT scans FROM realm_daily WHERE item_id=?", (iid,)).fetchone()
        self.assertEqual(row["scans"], 1)  # roll-up from sync 1 kept, not replaced by a partial day

    def test_history_merges_realm_and_region(self):
        store.archive_file(self.conn, SYNC1, now=NOW)
        store.archive_file(self.conn, SYNC2, now=NOW)
        data = store.history(self.conn, 2589, days=30, now=NOW)
        by_day = {d["day"]: d for d in data["days"]}
        today = by_day["2025-12-16"]
        self.assertEqual(today["median_price"], 97)
        self.assertEqual(today["scans"], 2)
        self.assertEqual(today["historical"], 105)
        self.assertEqual(today["sold_per_day"], 1520)
        self.assertEqual(today["region_market_value"], 100)

    def test_status(self):
        store.archive_file(self.conn, SYNC1, now=NOW)
        info = store.status(self.conn, now=NOW)
        self.assertEqual(len(info["datasets"]), 7)
        self.assertEqual(info["days_with_realm_scans"], 1)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "market.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out = StringIO()
        with redirect_stdout(out):
            code = main(list(argv))
        return code, out.getvalue()

    def test_archive_then_history(self):
        code, out = self.run_cli("archive", "--appdata", str(SYNC1), "--db", self.db)
        self.assertEqual(code, 0)
        self.assertIn("Archived 7 new dataset(s)", out)
        code, out = self.run_cli("archive", "--appdata", str(SYNC1), "--db", self.db, "--quiet")
        self.assertEqual(out, "")
        code, out = self.run_cli("history", "13444", "--db", self.db, "--days", "36500", "--json")
        data = json.loads(out)
        self.assertEqual(data["item"], "i:13444")
        code, out = self.run_cli("archive-status", "--db", self.db)
        self.assertIn("NON_COMMODITY_DATA", out)

    def test_missing_appdata(self):
        from contextlib import redirect_stderr
        err = StringIO()
        with redirect_stderr(err):
            code = main(["archive", "--appdata", "/nope/AppData.lua", "--db", self.db])
        self.assertEqual(code, 2)

    def test_gold(self):
        self.assertEqual(gold(1234567), "123g 45s")
        self.assertEqual(gold(4567), "45s 67c")
        self.assertEqual(gold(7), "7c")


if __name__ == "__main__":
    unittest.main()
