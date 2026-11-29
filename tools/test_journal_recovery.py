"""Tests for the recovery tool. Run: python -m unittest tools/test_journal_recovery.py"""

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import journal_recovery as jr  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parents[1]
EXPORT = REPO_ROOT / "gold-journal-recovery.json"


class RecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trades = jr.load_export(EXPORT)["trades"]

    def test_export_decodes_stringified_trades(self):
        self.assertEqual(len(self.trades), 40)
        self.assertIsInstance(self.trades[0], dict)

    def test_symbols_normalise_to_one_pair(self):
        pairs = {jr.normalise_symbol(trade["symbol"]) for trade in self.trades}
        self.assertEqual(pairs, {"XAUUSD"})

    def test_directions_normalise(self):
        self.assertEqual({jr.normalise_direction(t["dir"]) for t in self.trades}, {"LONG", "SHORT"})

    def test_legacy_rows_keep_their_local_hour(self):
        legacy = next(t for t in self.trades if not t.get("openedAt"))
        moment = jr.local_date(legacy, jr.timedelta(hours=2))
        self.assertEqual(moment.hour, legacy["hour"])
        self.assertEqual(moment.date().isoformat(), legacy["date"])

    def test_extension_rows_convert_from_utc(self):
        trade = next(t for t in self.trades if t.get("openedAt"))
        moment = jr.local_date(trade, jr.timedelta(hours=2))
        opened = datetime.fromisoformat(trade["openedAt"].replace("Z", "+00:00"))
        self.assertEqual(moment.timestamp(), opened.timestamp())

    def test_external_id_is_stable_for_every_trade(self):
        ids = [jr.external_id(trade) for trade in self.trades]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sum(1 for value in ids if value.startswith("legacy:")), 16)

    def test_outcome_conflicts_are_detected(self):
        conflicts = [t for t in self.trades if t["outcome"] != jr.expected_outcome(t)]
        self.assertEqual(len(conflicts), 6)

    def test_csv_rows_keep_the_analyzers_required_columns(self):
        row = jr.to_row(self.trades[0], jr.timedelta(hours=2))
        self.assertEqual(set(row), set(jr.CSV_COLUMNS))
        self.assertEqual(row["Pair"], "XAUUSD")

    def test_slim_export_drops_screenshots_and_trades_stay_json(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "slim.json"
            self.assertEqual(jr.export_slim(EXPORT, out), 0)
            payload = json.loads(out.read_text(encoding="utf-8"))
            trades = json.loads(payload["trades"])
            self.assertEqual(len(trades), 40)
            self.assertTrue(all("screenshot" not in trade for trade in trades))

    def test_restore_snippet_targets_the_journal_storage_key(self):
        snippet = jr.RESTORE_SNIPPET % {"key": jr.STORAGE_KEY}
        self.assertIn(f"const KEY = '{jr.STORAGE_KEY}';", snippet)
        self.assertIn("localStorage.setItem(KEY", snippet)
        self.assertNotIn("%(key)s", snippet)


if __name__ == "__main__":
    unittest.main()
