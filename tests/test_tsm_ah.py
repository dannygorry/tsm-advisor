"""tsm_ah.py stays the single entry point: legacy commands work and archive first; new ones route to tsmadv."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures"


class TsmAhTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        wow = Path(self.tmp.name) / "wow"
        addon = wow / "_forever_" / "Interface" / "AddOns" / "TradeSkillMaster_AppHelper"
        addon.mkdir(parents=True)
        shutil.copy(FIX / "AppData_sync1.lua", addon / "AppData.lua")
        self.env = {**os.environ, "WOW_ROOT": str(wow), "WOW_FLAVOR": "_forever_",
                    "TSM_ADVISOR_DB": str(Path(self.tmp.name) / "market.db"),
                    "TSM_ADVISOR_CHARS": str(Path(self.tmp.name) / "chars.json")}
        self.env.pop("TSM_APPDATA", None)

    def tearDown(self):
        self.tmp.cleanup()

    def run_ah(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "tsm_ah.py"), *args], env=self.env, cwd=self.tmp.name,
                              capture_output=True, text=True, timeout=60)

    def test_legacy_command_archives_first(self):
        r = self.run_ah("--no-names", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("AUCTIONDB_NON_COMMODITY_DATA", r.stdout)
        r = self.run_ah("archive-status")
        self.assertIn("NON_COMMODITY_DATA", r.stdout)

    def test_legacy_item_reads_base32(self):
        r = self.run_ah("--no-names", "--json", "item", "13444")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"minBuyout": 48000', r.stdout)

    def test_framework_commands_route(self):
        r = self.run_ah("--json", "history", "13444", "--days", "36500")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"item": "i:13444"', r.stdout)
        r = self.run_ah("advise", "13444", "--no-log")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("i:13444", r.stdout)


if __name__ == "__main__":
    unittest.main()
