import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path

from tsmadv import items, store, trends, tsm_public

FIX = Path(__file__).parent / "fixtures"
NOW = 1766000000  # 2026-12-17 19:33 UTC


class FakeResponse:
    def __init__(self, body, etag='"abc"', lm="Thu, 17 Dec 2026 15:05:00 GMT"):
        self.body = body.encode()
        self.headers = Message()
        self.headers["ETag"] = etag
        self.headers["Last-Modified"] = lm

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def __init__(self):
        self.requests = []
        self.not_modified = False

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        if self.not_modified:
            raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", Message(), None)
        name = "tsm_region_items.csv" if "/region/" in req.full_url else "tsm_realm_items.csv"
        return FakeResponse((FIX / name).read_text())


class TsmPublicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = store.connect(Path(self.tmp.name) / "m.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_labels_and_urls(self):
        self.assertEqual(tsm_public.realm_label("roleplay-pvp-alliance"), "Roleplay PvP-Alliance")
        self.assertEqual(tsm_public.realm_label("normal-horde"), "Normal-Horde")
        with self.assertRaises(ValueError):
            tsm_public.realm_label("roleplay-pvp-goblin")
        self.assertEqual(tsm_public.realm_url("us", "pvp-horde"),
                         "https://public-data.tradeskillmaster.com/forever/us/realm/pvp-horde/items.csv")

    def test_parse(self):
        ds, names = tsm_public.parse_realm_csv((FIX / "tsm_realm_items.csv").read_text(), "R-A")
        self.assertEqual(names["i:2447"], "Peacebloom")
        scan, hist = ds
        self.assertEqual(store.target_table(scan.fields), "realm_scan")
        self.assertEqual(store.target_table(hist.fields), "realm_hist")
        self.assertEqual(scan.rows[2]["minBuyout"], None)  # none listed
        rds, _ = tsm_public.parse_region_csv((FIX / "tsm_region_items.csv").read_text(), "Forever-US")
        self.assertAlmostEqual(rds[0].rows[0]["regionSalePercent"], 41.2)
        self.assertAlmostEqual(trends.sale_rate(rds[0].rows[0]["regionSalePercent"]), 0.412)

    def test_fetch_archives_and_respects_limits(self):
        opener = FakeOpener()
        rep = tsm_public.fetch(self.conn, now=NOW, opener=opener)
        self.assertEqual([f["status"] for f in rep["files"]], [200, 200])
        self.assertEqual(len(rep["archived"]["added"]), 3)
        self.assertEqual(items.get(self.conn, 13510)["name"], "Flask of the Titans")
        hist = store.history(self.conn, 2447, days=3, now=NOW)["days"][0]
        self.assertEqual((hist["median_price"], hist["historical"], hist["sold_per_day"]), (45, 60, 1530.5))
        # within the hour: no request at all
        rep = tsm_public.fetch(self.conn, now=NOW + 600, opener=opener)
        self.assertEqual({f["status"] for f in rep["files"]}, {"too_soon"})
        self.assertEqual(len(opener.requests), 2)
        # later: conditional request, server says unchanged
        opener.not_modified = True
        rep = tsm_public.fetch(self.conn, now=NOW + 4000, opener=opener)
        self.assertEqual({f["status"] for f in rep["files"]}, {"not_modified"})
        self.assertEqual(opener.requests[-1].get_header("If-none-match"), '"abc"')
        self.assertIn("tsm-advisor", opener.requests[-1].get_header("User-agent"))

    def test_report_flags_missing_listings(self):
        tsm_public.fetch(self.conn, now=NOW, opener=FakeOpener())
        r = trends.item_report(self.conn, 2447, realm="Roleplay PvP-Alliance", now=NOW)
        self.assertIn("no_listing_counts", r.flag_names())
        self.assertEqual(r.latest["min_buyout"], 45)

    def test_tsm_names_still_get_categories(self):
        tsm_public.fetch(self.conn, now=NOW, opener=FakeOpener())
        self.assertIn("i:13510", items.needing_fetch(self.conn, now=NOW))


if __name__ == "__main__":
    unittest.main()
