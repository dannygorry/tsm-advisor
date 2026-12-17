import math
import tempfile
import unittest
from pathlib import Path

from tsmadv import store, trends
from tests import synth


class StatsTests(unittest.TestCase):
    def test_theil_sen_ignores_outlier(self):
        xs = list(range(10))
        ys = [2 * x for x in xs]
        ys[5] = 1000
        self.assertAlmostEqual(trends.theil_sen(xs, ys), 2.0)

    def test_drawdown(self):
        self.assertAlmostEqual(trends.max_drawdown([100, 120, 60, 90]), 50.0)

    def test_sale_rate_scaling(self):
        self.assertAlmostEqual(trends.sale_rate(42), 0.42)
        self.assertAlmostEqual(trends.sale_rate(4200), 0.42)
        self.assertIsNone(trends.sale_rate(None))


class TrendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = store.connect(Path(self.tmp.name) / "m.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _market(self, d):
        weekday = d % 7  # DAY0 is a Monday
        return {
            # +3% a day, about +23%/week
            "i:1": (int(10000 * math.exp(0.03 * d)), 20),
            # -3% a day
            "i:2": (int(10000 * math.exp(-0.03 * d)), 20),
            # flat, but supply crashes on the last day while price holds
            "i:3": (5000 if d < 27 else 5200, 30 if d < 27 else 5),
            # cheap on Tuesday (reset), dear on Saturday
            "i:4": ({1: 8000, 5: 12000}.get(weekday, 10000), 25),
            # one listing only
            "i:5": (90000, 1),
        }

    def _region(self, d):
        return {
            "i:1": (10000, 100 if d < 21 else 200, 40),
            "i:2": (10000, 100, 40),
            "i:3": (5000, 100, 40),
            "i:4": (10000, 100, 40),
            "i:5": (20000, 1, 5),  # price 4.5x region value, sale rate 5%
        }

    def _build(self, days=28):
        return synth.build(self.conn, days, self._market, region_fn=self._region)

    def test_rising_and_falling(self):
        now = self._build()
        r1 = trends.item_report(self.conn, "i:1", now=now)
        self.assertEqual(r1.trend_long["direction"], "rising")
        self.assertAlmostEqual(r1.trend_long["pct_per_week"], (math.exp(0.21) - 1) * 100, delta=1)
        r2 = trends.item_report(self.conn, "i:2", now=now)
        self.assertEqual(r2.trend_7d["direction"], "falling")
        movers = trends.scan_trends(self.conn, now=now)
        self.assertEqual(movers["rising"][0]["item"], "i:1")
        self.assertEqual(movers["falling"][0]["item"], "i:2")
        self.assertNotIn("i:3", [e["item"] for e in movers["rising"] + movers["falling"]])

    def test_supply_crash(self):
        now = self._build()
        r = trends.item_report(self.conn, "i:3", now=now)
        self.assertEqual(r.supply["state"], "crash")
        self.assertIn("i:3", [e["item"] for e in trends.scan_trends(self.conn, now=now)["crash"]])

    def test_weekly_cycle(self):
        now = self._build()
        c = trends.item_report(self.conn, "i:4", now=now).cycle
        self.assertEqual(c["cheapest_day"], "Tue")
        self.assertEqual(c["dearest_day"], "Sat")
        self.assertTrue(c["reliable"])

    def test_steady_trend_is_not_a_cycle(self):
        now = self._build()
        c = trends.item_report(self.conn, "i:1", now=now).cycle
        self.assertFalse(c["reliable"])

    def test_demand_shift(self):
        now = self._build()
        d = trends.item_report(self.conn, "i:1", now=now).demand
        self.assertEqual(d["state"], "rising")

    def test_flags_thin_and_suspicious(self):
        now = self._build()
        r = trends.item_report(self.conn, "i:5", now=now)
        self.assertIn("thin", r.flag_names())
        whys = " ".join(f["why"] for f in r.flags)
        self.assertIn("over 3x the region value", whys)
        self.assertIn("sale rate", whys)
        clean = trends.item_report(self.conn, "i:2", now=now)
        self.assertEqual(clean.flags, [])

    def test_young_history_and_stale(self):
        now = self._build(days=3)
        r = trends.item_report(self.conn, "i:1", now=now + 10 * 3600)
        names = r.flag_names()
        self.assertIn("young_history", names)
        self.assertIn("stale", names)
        self.assertIsNone(r.trend_7d)
        self.assertIsNone(r.cycle)

    def test_unknown_item(self):
        self._build(days=1)
        r = trends.item_report(self.conn, "i:999")
        self.assertIn("young_history", r.flag_names())

    def test_cli_runs(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from tsmadv.cli import main
        self._build()
        db = str(Path(self.tmp.name) / "m.db")
        for argv in (["trends"], ["report", "i:4"], ["cycles", "i:4"], ["report", "i:4", "--json"]):
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(argv + ["--db", db]), 0)
            self.assertTrue(out.getvalue())


if __name__ == "__main__":
    unittest.main()
