import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from lib.state import load_json
from send_adapter import BrowserAdapter, DryRunAdapter, ManualAdapter
from send_comments import precheck


class SendingTest(unittest.TestCase):
    def setUp(self):
        self.strategy = load_json(ROOT / "config/strategy.json", {})
        self.account = {"id": "main", "enabled": True, "daily_limit": 1, "health": "ok", "cooldown_until": None}
        self.now = datetime(2026, 12, 4, 10, 0, 0)

    def test_global_zero_limit_blocks_real_send(self):
        self.assertIn("global_daily_limit", precheck(self.account, self.strategy, [], self.now, 1))

    def test_disabled_and_cooldown_block(self):
        strategy = dict(self.strategy, daily_external_post_limit=5)
        disabled = dict(self.account, enabled=False)
        self.assertIn("account_disabled", precheck(disabled, strategy, [], self.now, 1))
        cooling = dict(self.account, cooldown_until="2026-12-05")
        self.assertIn("account_in_cooldown", precheck(cooling, strategy, [], self.now, 1))

    def test_account_quota_and_interval(self):
        strategy = dict(self.strategy, daily_external_post_limit=5, minimum_interval_minutes=30)
        records = [{"account_id": "main", "date": "2026-12-04", "timestamp": "2026-12-04T09:50:00", "external_posted": True}]
        reasons = precheck(self.account, strategy, records, self.now, 1)
        self.assertIn("account_daily_limit", reasons)
        self.assertIn("minimum_interval_not_met", reasons)

    def test_explicit_account_and_confirmation_required(self):
        draft = {"id": "d1", "status": "approved"}
        with self.assertRaises(NotImplementedError):
            BrowserAdapter().process(draft)
        with self.assertRaises(PermissionError):
            BrowserAdapter().process(draft, account=self.account, strategy=self.strategy, confirm=False)

    def test_dry_run_and_manual_never_post(self):
        approved = {"id": "d1", "status": "approved"}
        self.assertFalse(DryRunAdapter().process(approved, account=self.account)["external_posted"])
        result = ManualAdapter().process(approved, account=self.account)
        self.assertEqual(result["status"], "awaiting_manual_post")
        self.assertFalse(result["external_posted"])


if __name__ == "__main__":
    unittest.main()
