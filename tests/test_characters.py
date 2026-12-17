import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from tsmadv.characters import Roster, normalize_profession
from tsmadv.cli import main


class CharacterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "characters.json"

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *argv):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv) + ["--chars", str(self.path)])
        return code, out.getvalue(), err.getvalue()

    def test_profession_names(self):
        self.assertEqual(normalize_profession("first_aid"), "First Aid")
        self.assertEqual(normalize_profession(" ALCHEMY "), "Alchemy")
        with self.assertRaises(ValueError):
            normalize_profession("Archaeology-ish")

    def test_toggle_changes_active_professions(self):
        r = Roster.load(self.path)
        r.add("Main", ["Alchemy", "Herbalism"])
        r.add("Alt", ["Enchanting", "alchemy"])
        self.assertEqual(r.active_professions()["Alchemy"], ["Main", "Alt"])
        r.toggle("alt", False)
        self.assertEqual(r.active_professions(), {"Alchemy": ["Main"], "Herbalism": ["Main"]})
        r.save()
        again = Roster.load(self.path)
        self.assertFalse(again.find("Alt").enabled)

    def test_cli_flow(self):
        self.assertEqual(self.cli("chars", "add", "Main", "--prof", "Alchemy", "--prof", "Herbalism")[0], 0)
        self.assertEqual(self.cli("chars", "add", "Alt", "--prof", "Tailoring")[0], 0)
        code, out, _ = self.cli("chars", "off", "Alt")
        self.assertIn("[off] Alt", out)
        code, out, _ = self.cli("chars", "profs", "Alt", "--prof", "Enchanting", "--prof", "Tailoring")
        self.assertIn("Enchanting, Tailoring", out)
        code, out, _ = self.cli("chars", "profile", "--set", "max_hold_days=7", "--set", "gold_budget=5000")
        self.assertIn("max_hold_days=7", out)
        code, out, _ = self.cli("chars", "--json")
        data = json.loads(out)
        self.assertEqual(data["active_professions"], {"Alchemy": ["Main"], "Herbalism": ["Main"]})
        self.assertEqual(data["profile"]["gold_budget"], 5000)

    def test_cli_errors(self):
        self.assertEqual(self.cli("chars", "off", "Nobody")[0], 2)
        self.assertEqual(self.cli("chars", "add", "X", "--prof", "Juggling")[0], 2)
        self.assertEqual(self.cli("chars", "on")[0], 2)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
