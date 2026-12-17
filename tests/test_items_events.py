import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from unittest import mock

from tsmadv import events, items, store
from tsmadv.blizzard import BlizzardClient, MissingCredentials, RateLimiter
from tests import synth

PEACEBLOOM = {"id": 2447, "name": "Peacebloom", "quality": {"type": "COMMON"},
              "item_class": {"id": 7, "name": "Trade Goods"}, "item_subclass": {"id": 9, "name": "Herb"},
              "level": 5, "required_level": 0, "purchase_price": 20, "sell_price": 5}
FLASK = {"id": 13510, "name": "Flask of the Titans",
         "item_class": {"name": "Consumable"}, "item_subclass": {"name": "Flask"}}


class FakeTransport:
    """Answers like Blizzard: token, then items known only in the second namespace."""

    def __init__(self, known_ns="static-classic1x-us", items_by_id=None):
        self.calls = []
        self.known_ns = known_ns
        self.items = items_by_id or {2447: PEACEBLOOM, 13510: FLASK}

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers))
        if url.startswith("https://oauth.battle.net/token"):
            return 200, json.dumps({"access_token": "tok", "expires_in": 86399}).encode()
        assert headers["Authorization"] == "Bearer tok"
        item_id = int(url.split("/item/")[1].split("?")[0])
        if f"namespace={self.known_ns}" in url and item_id in self.items:
            return 200, json.dumps(self.items[item_id]).encode()
        return 404, b"{}"


def client(transport):
    return BlizzardClient("id", "secret", transport=transport,
                          limiter=RateLimiter(per_second=1000, sleep=lambda s: None))


class BlizzardTests(unittest.TestCase):
    def test_missing_env_credentials(self):
        with mock.patch.dict(os.environ, {"BLIZZARD_CLIENT_ID": "", "BLIZZARD_CLIENT_SECRET": ""}):
            with self.assertRaises(MissingCredentials):
                BlizzardClient.from_env()

    def test_repr_hides_secret(self):
        c = BlizzardClient("my-id", "my-secret")
        self.assertNotIn("my-secret", repr(c))
        self.assertNotIn("my-id", repr(c))

    def test_namespace_fallback_is_remembered(self):
        t = FakeTransport()
        c = client(t)
        self.assertEqual(c.item(2447)["name"], "Peacebloom")
        self.assertEqual(c.namespace_used, "static-classic1x-us")
        t.calls.clear()
        c.item(13510)
        gets = [u for m, u, h in t.calls if m == "GET"]
        self.assertEqual(len(gets), 1)  # went straight to the remembered namespace
        self.assertIsNone(c.item(99999))

    def test_token_fetched_once(self):
        t = FakeTransport()
        c = client(t)
        c.item(2447)
        c.item(13510)
        self.assertEqual(sum(1 for m, u, h in t.calls if "oauth" in u), 1)

    def test_rate_limiter_sleeps(self):
        clock = [0.0]
        slept = []
        lim = RateLimiter(per_second=2, clock=lambda: clock[0], sleep=lambda s: slept.append(s))
        lim.wait()
        lim.wait()
        self.assertAlmostEqual(slept[0], 0.5)


class ItemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = store.connect(Path(self.tmp.name) / "m.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_categorize(self):
        self.assertEqual(items.categorize("Consumable", "Flask"), "flask")
        self.assertEqual(items.categorize("Consumable", "Something New"), "consumable")
        self.assertEqual(items.categorize("Trade Goods", "Herb"), "herb")
        self.assertIsNone(items.categorize("Quest", None))

    def test_fetch_caches_and_expires(self):
        now = synth.build(self.conn, 1, lambda d: {"i:2447": (20, 5), "i:13510": (900000, 2), "i:777": (1, 1)})
        todo = items.needing_fetch(self.conn, now=now)
        self.assertEqual(sorted(todo), ["i:13510", "i:2447", "i:777"])
        result = items.fetch(self.conn, client(FakeTransport()), todo, now=now)
        self.assertEqual((result["fetched"], result["unknown"]), (2, 1))
        self.assertEqual(items.category_of(self.conn, 2447), "herb")
        self.assertEqual(items.get(self.conn, 13510)["name"], "Flask of the Titans")
        self.assertEqual(items.needing_fetch(self.conn, now=now), [])
        # 31 days later Blizzard data must be refreshed; the miss is retried too.
        later = now + 31 * 86400
        self.assertEqual(len(items.needing_fetch(self.conn, now=later)), 3)
        self.assertEqual(items.purge_expired(self.conn, now=later), 2)

    def test_override_wins(self):
        self.assertEqual(items.category_of(self.conn, "i:5", {"i:5": "flask"}), "flask")

    def test_new_items(self):
        def market(d):
            m = {"i:1": (100, 5)}
            if d >= 9:
                m["i:2"] = (500, 3)
            return m
        now = synth.build(self.conn, 10, market)
        new = [r["item"] for r in items.new_items(self.conn, days=3, now=now)]
        self.assertEqual(new, ["i:2"])


class EventTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "m.db")
        self.conn = store.connect(self.db)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_add_dedupes_and_validates(self):
        eid = events.add(self.conn, "2027-03-02", "new_raid", "Spring raids", ["new_dungeon"], certainty="estimated")
        self.assertIsNotNone(eid)
        self.assertIsNone(events.add(self.conn, "2027-03-02", "new_raid", "Spring raids", []))
        with self.assertRaises(ValueError):
            events.add(self.conn, "2027-13-40", "new_raid", "Bad date", [])
        e = events.list_events(self.conn)[0]
        self.assertEqual(e["tags"], ["new_dungeon", "new_raid"])

    def test_seed_is_idempotent(self):
        n = events.seed(self.conn)
        self.assertGreaterEqual(n, 4)
        self.assertEqual(events.seed(self.conn), 0)

    def test_demand_phase(self):
        rule = {"lead_days": 14, "peak_days": 10, "decay_days": 20}
        day = date(2027, 3, 2)
        self.assertIsNone(events.demand_phase(rule, day, date(2027, 2, 1)))
        self.assertEqual(events.demand_phase(rule, day, date(2027, 2, 16)), ("build_up", 0.5))
        self.assertEqual(events.demand_phase(rule, day, date(2027, 3, 5))[0], "peak")
        self.assertEqual(events.demand_phase(rule, day, date(2027, 3, 22)), ("fading", 0.5))
        self.assertIsNone(events.demand_phase(rule, day, date(2027, 4, 30)))

    def test_impacts_weight_by_certainty(self):
        events.add(self.conn, "2027-03-02", "new_raid", "Spring raids", [], certainty="estimated")
        events.add(self.conn, "2027-03-02", "new_raid", "Dated raid", [], certainty="announced")
        found = events.impacts(self.conn, today=date(2027, 2, 25))
        by_name = {f["event"]: f for f in found}
        self.assertEqual(by_name["Dated raid"]["phase"], "build_up")
        self.assertGreater(by_name["Dated raid"]["weight"], by_name["Spring raids"]["weight"])
        self.assertIn("flask", by_name["Dated raid"]["categories"])
        upcoming = events.impacts(self.conn, today=date(2027, 1, 20))
        self.assertTrue(upcoming and all(f["phase"] == "upcoming" for f in upcoming))

    def test_profession_categories(self):
        cats = events.profession_categories(["Alchemy", "Herbalism"])
        self.assertEqual(cats["herb"], ["Alchemy", "Herbalism"])
        self.assertIn("flask", cats)

    def test_cli(self):
        from tsmadv.cli import main
        for argv in (["event", "seed"], ["event", "list", "--all"],
                     ["event", "add", "--date", "2027-01-15", "--kind", "holiday", "--title", "Test fair"],
                     ["outlook", "--horizon", "400"], ["items", "new"], ["items", "set", "i:5", "--category", "flask"]):
            out = StringIO()
            with redirect_stdout(out), redirect_stderr(StringIO()):
                self.assertEqual(main(argv + ["--db", self.db]), 0, argv)
        self.assertEqual(items.category_of(self.conn, "i:5"), "flask")

    def test_cli_fetch_without_keys(self):
        from tsmadv.cli import main
        synth.build(self.conn, 1, lambda d: {"i:1": (1, 1)})
        err = StringIO()
        with mock.patch.dict(os.environ, {"BLIZZARD_CLIENT_ID": "", "BLIZZARD_CLIENT_SECRET": ""}), \
                redirect_stdout(StringIO()), redirect_stderr(err):
            self.assertEqual(main(["items", "fetch", "--db", self.db]), 2)
        self.assertIn("BLIZZARD_CLIENT_ID", err.getvalue())


if __name__ == "__main__":
    unittest.main()
