import math
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from tsmadv import events, items, predict, store
from tsmadv.characters import Roster
from tests import synth

DAYS = 30


def market(d):
    return {
        # flip: 60% of its 10g region value, sells well
        "i:10": (60000, 20, 98000),
        # flask: rising into a raid
        "i:11": (int(20000 * math.exp(0.02 * d)), 30),
        # overpriced vs baseline
        "i:12": (150000, 10),
        # falling and flooding
        "i:13": (int(30000 * math.exp(-0.03 * d)), 20 if d < DAYS - 1 else 80),
        # suspicious: 5x region value
        "i:14": (500000, 4),
        # dull: at baseline, flat
        "i:15": (40000, 15),
    }


def region(d):
    return {
        "i:10": (100000, 500, 45), "i:11": (25000, 300, 40), "i:12": (100000, 50, 30),
        "i:13": (30000, 100, 40), "i:14": (100000, 5, 30), "i:15": (40000, 100, 40),
    }


class PredictTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "m.db")
        self.conn = store.connect(self.db)
        predict.ensure_schema(self.conn)
        self.now = synth.build(self.conn, DAYS, market, region_fn=region)
        for item, cat in (("i:10", "leather"), ("i:11", "flask"), ("i:12", "gem"), ("i:13", "cloth"),
                          ("i:14", "gear"), ("i:15", "ammo")):
            items.save(self.conn, {"item": item, "category": cat, "source": "manual", "fetched_at": self.now})
        # raid opens 10 days after "now" (2025-12-30)
        events.add(self.conn, "2026-01-09", "new_raid", "Test raid", [], source_url="https://example.invalid")
        self.roster = Roster(path=Path(self.tmp.name) / "chars.json")
        self.roster.add("Main", ["Leatherworking", "Skinning"])
        self.roster.profile["gold_budget"] = 1000

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def call(self, item):
        return predict.build_call(self.conn, item, now=self.now, roster=self.roster)

    def test_flip(self):
        c = self.call("i:10")
        self.assertEqual((c.action, c.strategy, c.direction), ("buy", "flip", "up"))
        self.assertEqual(c.horizon_days, 2)
        self.assertEqual(c.target_price, 100000)
        self.assertTrue(any(e["signal"] == "profession" for e in c.evidence))
        self.assertEqual(c.max_spend, 1000 * 10000 // 10)

    def test_slow_seller_is_not_a_flip(self):
        # i:14-style region data but cheap: few sales a day
        def slow_region(d):
            r = region(d)
            r["i:10"] = (100000, 0.5, 10)
            return r
        conn = store.connect(Path(self.tmp.name) / "slow.db")
        now = synth.build(conn, 3, market, region_fn=slow_region)
        c = predict.build_call(conn, "i:10", now=now, roster=self.roster)
        conn.close()
        self.assertEqual(c.action, "hold")
        self.assertTrue(any("not a quick flip" in e["text"] for e in c.evidence))

    def test_realm_wide_drop_caps_flip_target(self):
        from tsmadv.appdata import Dataset
        # Realm has traded at 6g recently; its own market value is 7g; region says 10g.
        ds = Dataset(tag="PUBLIC_REALM_SCAN", realm=synth.REALM, download_time=self.now - 600,
                     fields=["itemString", "minBuyout", "marketValue", "marketValueRecent"],
                     rows=[{"itemString": "i:10", "minBuyout": 60000, "marketValue": 72000, "marketValueRecent": 60000}])
        store.ingest(self.conn, [ds], now=self.now)
        c = self.call("i:10")
        self.assertEqual((c.action, c.target_price), ("buy", 72000))
        self.assertTrue(any(e["signal"] == "recent" for e in c.evidence))

    def test_stockpile_into_raid(self):
        c = self.call("i:11")
        self.assertEqual((c.action, c.strategy), ("buy", "stockpile"))
        self.assertEqual(c.rule, "new_raid")
        self.assertEqual(c.horizon_days, 13)  # 10 days to the raid + 3 into it, under the 14-day hold
        self.assertIn(c.confidence, ("medium", "high"))
        signals = {e["signal"] for e in c.evidence if e["direction"] == "up"}
        self.assertTrue({"event", "trend"} <= signals)

    def test_far_event_is_only_a_note(self):
        self.conn.execute("DELETE FROM event")
        events.add(self.conn, "2026-02-20", "new_raid", "Far raid", [])
        c = self.call("i:11")
        self.assertFalse(any(e["signal"] == "event" and e["direction"] == "up" for e in c.evidence))
        self.assertTrue(any("start stocking around" in e["text"] for e in c.evidence))

    def test_post_and_avoid_and_skip(self):
        self.assertEqual(self.call("i:12").action, "post")
        bad = self.call("i:13")
        self.assertEqual((bad.action, bad.strategy, bad.direction), ("skip", "avoid", "down"))
        sus = self.call("i:14")
        self.assertEqual(sus.action, "skip")
        self.assertIn("suspicious", {f["flag"] for f in sus.flags})

    def test_hold(self):
        c = self.call("i:15")
        self.assertEqual(c.action, "hold")

    def test_predict_logs_once(self):
        res = predict.predict(self.conn, now=self.now, roster=self.roster)
        self.assertIn("i:10", [c.item for c in res["flip"]])
        self.assertIn("i:11", [c.item for c in res["stockpile"]])
        self.assertIn("i:12", [c.item for c in res["sell"]])
        n = self.conn.execute("SELECT COUNT(*) FROM prediction").fetchone()[0]
        predict.predict(self.conn, now=self.now + 3600, roster=self.roster)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM prediction").fetchone()[0], n)
        mine = predict.predict(self.conn, now=self.now, roster=self.roster, mine_only=True, log=False)
        self.assertNotIn("i:12", [c.item for c in mine["sell"]])

    def test_scoring(self):
        res = predict.predict(self.conn, now=self.now, roster=self.roster)
        # Continue the market: the flip item recovers to 9g, the flask keeps rising, the overpriced item drops.
        def later(d):
            m = market(d)
            m["i:10"] = (90000, 20, 95000)
            m["i:12"] = (100000, 10)
            return m
        for d in range(DAYS, DAYS + 16):
            ds = [synth.scan(synth.DAY0 + d * 86400 + s * 21600, later(d)) for s in range(4)]
            store.ingest(self.conn, ds, now=synth.DAY0 + (d + 1) * 86400)
        end = synth.DAY0 + (DAYS + 16) * 86400
        out = predict.score_due(self.conn, now=end)
        self.assertGreaterEqual(out["scored"], 3)
        rows = {r["item"]: r for r in self.conn.execute(
            "SELECT p.item, p.strategy, s.hit, s.return_pct, s.brier FROM prediction p "
            "JOIN prediction_score s ON s.prediction_id = p.id")}
        self.assertEqual(rows["i:10"]["hit"], 1)
        self.assertAlmostEqual(rows["i:10"]["return_pct"], (90000 * 0.95 - 60000) / 60000 * 100, places=1)
        self.assertEqual(rows["i:12"]["hit"], 1)
        card = predict.scorecard(self.conn)
        self.assertTrue(card["by_confidence"])
        self.assertTrue(card["by_signal"])
        self.assertEqual(predict.score_due(self.conn, now=end)["scored"], 0)

    def test_cli(self):
        from tsmadv.cli import main
        self.roster.save()
        chars = str(self.roster.path)
        for argv in (["predict", "--no-log", "--min-price", "0"], ["advise", "i:11"], ["score"], ["scorecard"],
                     ["predict", "--json", "--min-price", "0"]):
            out = StringIO()
            with redirect_stdout(out):
                code = main(argv + ["--db", self.db] + (["--chars", chars] if argv[0] in ("predict", "advise") else []))
            self.assertEqual(code, 0, argv)
            self.assertTrue(out.getvalue())


if __name__ == "__main__":
    unittest.main()
