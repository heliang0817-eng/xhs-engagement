import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from accounts import attempts_today, remaining_quota
from lib.state import append_jsonl, load_json, save_json
from report import render_report
from review_queue import approve_draft
from rotation import account_pool_status, precheck, select_account
from run_daily import force_replay_block
from send_adapter import BrowserAdapter, DryRunAdapter, ManualAdapter, auto_submit_authorized
from send_comments import build_record, process_sends
from send_state import (
    attempts_on, batch_records, confirmed_for_batch, is_attempt, post_reentry_block,
)
from send_status import reconciliation_error
from xhs_auth import AccountAuthError, verify_account_identity


class SendingTest(unittest.TestCase):
    def setUp(self):
        self.strategy = load_json(ROOT / "config/strategy.json", {})
        self.account = {"id": "main", "enabled": True, "daily_limit": 1, "health": "ok", "cooldown_until": None}
        self.now = datetime(2026, 12, 4, 10, 0, 0)

    def test_global_zero_limit_blocks_real_send(self):
        zero_limit = dict(self.strategy, daily_external_post_limit=0)
        self.assertIn("global_daily_limit", precheck(self.account, zero_limit, [], self.now, 1))

    def test_browser_auto_submit_config_cannot_bypass_full_auto_authorization(self):
        config = dict(self.strategy, browser={**self.strategy["browser"], "auto_submit": True})
        self.assertFalse(auto_submit_authorized(config))
        self.assertTrue(auto_submit_authorized({**config, "_full_auto_authorized": True}))

    def test_reconciliation_keeps_prior_submission_as_quota_attempt(self):
        record = {
            "submission_attempted": False, "prior_submission_attempted": True,
            "external_posted": False, "status": "comment_invisible",
        }
        self.assertTrue(is_attempt(record))

    def test_send_record_keeps_v2_audit_chain(self):
        draft = {
            "id": "d1", "post_id": "p1", "post_title": "真实帖子",
            "post_url": "https://www.xiaohongshu.com/explore/p1", "selected_variant": 0,
            "voice_profile": "practical_peer",
            "content_generation": {"source": "host_ai", "prompt_version": "comment-v2"},
            "product_point": {"id": "point-1"},
            "variants": [{
                "style": "breakdown", "text": "实际评论", "used_evidence": ["逐字细节"],
                "addressed_detail": "逐字细节", "micro_action": "先听熟一句",
            }],
            "image_decision": {},
        }
        record = build_record(draft, "2026-12-04", "browser", self.account, False, "a1", self.now)
        self.assertEqual(record["voice_profile"], "practical_peer")
        self.assertEqual(record["variant_style"], "breakdown")
        self.assertEqual(record["prompt_version"], "comment-v2")
        self.assertEqual(record["addressed_detail"], "逐字细节")
        self.assertEqual(record["used_evidence"], ["逐字细节"])

    def test_account_remaining_quota_counts_pending_submission(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            append_jsonl(root / "state/sent_log.jsonl", {
                "account_id": "main", "date": "2026-12-04", "timestamp": "2026-12-04T09:50:00",
                "status": "submitted_unverified", "submission_attempted": True,
                "external_posted": False,
            })
            with patch("accounts.ROOT", root), patch("accounts.find_account", return_value=self.account):
                self.assertEqual(len(attempts_today("main", "2026-12-04")), 1)
                self.assertEqual(remaining_quota("main", "2026-12-04"), 0)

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

    def test_unverified_submission_counts_as_attempt_not_confirmed_post(self):
        record = {
            "draft_id": "d1", "account_id": "main", "date": "2026-12-04",
            "batch_date": "2026-12-04", "timestamp": "2026-12-04T09:50:00",
            "status": "submitted_unverified", "external_posted": False,
            "submission_attempted": True,
        }
        self.assertTrue(is_attempt(record))
        self.assertEqual(confirmed_for_batch([record], "2026-12-04"), [])
        reasons = precheck(
            self.account,
            dict(self.strategy, daily_external_post_limit=5, minimum_interval_minutes=30),
            [record], self.now, 1,
        )
        self.assertIn("account_daily_limit", reasons)
        self.assertIn("minimum_interval_not_met", reasons)

    def test_auto_rotation_uses_least_recently_used_available_account(self):
        accounts = {"accounts": [
            dict(self.account, id="a", daily_limit=5),
            dict(self.account, id="b", daily_limit=5),
        ]}
        strategy = dict(self.strategy, daily_external_post_limit=10, minimum_interval_minutes=0)
        records = []
        first, reasons = select_account("auto", strategy, records, self.now, accounts)
        self.assertEqual((first["id"], reasons), ("a", []))
        records.append({
            "account_id": "a", "date": "2026-12-04", "timestamp": "2026-12-04T10:00:00",
            "status": "submitted_unverified", "submission_attempted": True,
        })
        second, _ = select_account("auto", strategy, records, self.now + timedelta(minutes=1), accounts)
        self.assertEqual(second["id"], "b")
        records.append({
            "account_id": "b", "date": "2026-12-04", "timestamp": "2026-12-04T10:01:00",
            "status": "submitted_unverified", "submission_attempted": True,
        })
        third, _ = select_account("auto", strategy, records, self.now + timedelta(minutes=2), accounts)
        self.assertEqual(third["id"], "a")

    def test_auto_rotation_skips_unavailable_accounts(self):
        accounts = {"accounts": [
            dict(self.account, id="a", health="restricted"),
            dict(self.account, id="b", enabled=False),
        ]}
        account, reasons = select_account(
            "auto", dict(self.strategy, daily_external_post_limit=5), [], self.now, accounts,
        )
        self.assertIsNone(account)
        self.assertEqual(reasons, ["no_available_account"])

    def test_submitted_or_posted_draft_cannot_be_approved_again(self):
        for status in ("submitted_unverified", "posted", "send_failed"):
            with self.subTest(status=status):
                data = {"drafts": [{"id": "d1", "status": status}]}
                with self.assertRaisesRegex(ValueError, "防止重复发送"):
                    approve_draft(data, "d1")

    def test_latest_visibility_state_drives_report_and_sent_comment_detail(self):
        records = [{
            "draft_id": "d1", "account_id": "a", "date": "2026-12-04", "batch_date": "2026-12-04",
            "timestamp": "2026-12-04T10:00:00", "status": "submitted_unverified",
            "external_posted": False, "submission_attempted": True,
        }, {
            "draft_id": "d1", "account_id": "a", "date": "2026-12-04", "batch_date": "2026-12-04",
            "timestamp": "2026-12-04T10:05:00", "status": "confirmed_posted",
            "external_posted": True, "submission_attempted": False,
            "post_id": "p1", "post_title": "真实帖子", "post_url": "https://example.invalid/p1",
            "comment": "实际发出的最终评论", "image_asset_id": "photo-1",
        }]
        self.assertEqual(len(batch_records(records, "2026-12-04")), 1)
        self.assertEqual(len(confirmed_for_batch(records, "2026-12-04")), 1)
        drafts = {"drafts": [{
            "post_title": "草稿帖子", "status": "posted", "priority_score": 1,
            "priority_band": "C", "pain_point": "general", "pain_points": ["general"],
            "selected_variant": 0, "variants": [{"text": "未发送草稿", "used_evidence": []}],
            "image_decision": {}, "analysis_basis": {}, "risk_checks": {},
        }]}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            append_jsonl(root / "state/sent_log.jsonl", records[0])
            append_jsonl(root / "state/sent_log.jsonl", records[1])
            with patch("report.ROOT", root):
                content = render_report("2026-12-04", {"selected": [], "rejected": []}, drafts)
        self.assertIn("确认发送并可见：1", content)
        self.assertIn("实际发出的最终评论", content)
        self.assertIn("账号：a", content)
        self.assertIn("## 实际发送记录", content)

    def test_post_level_reentry_guard_crosses_batches_and_allows_verified_invisible(self):
        draft = {"post_id": "p1", "post_url": "https://example.invalid/p1"}
        records = [{
            "draft_id": "old-draft", "batch_date": "2026-12-03", "post_id": "p1",
            "post_url": "https://example.invalid/p1", "status": "submitted_unverified",
            "external_posted": False, "submission_attempted": True,
        }]
        self.assertEqual(post_reentry_block(records, draft), "post_submission_requires_reconciliation")
        records.append({
            "draft_id": "old-draft", "batch_date": "2026-12-03", "post_id": "p1",
            "post_url": "https://example.invalid/p1", "status": "comment_invisible",
            "external_posted": False, "submission_attempted": False,
        })
        self.assertIsNone(post_reentry_block(records, draft))
        records.append({"post_id": "p1", "status": "confirmed_posted", "external_posted": True})
        self.assertEqual(post_reentry_block(records, draft), "post_already_confirmed")

    def test_force_replay_protects_review_and_send_state(self):
        pending = {"drafts": [{"id": "d1", "status": "pending_review"}]}
        self.assertIsNone(force_replay_block(pending, [], "2026-12-04"))
        approved = {"drafts": [{"id": "d1", "status": "approved"}]}
        self.assertEqual(force_replay_block(approved, [], "2026-12-04"), "existing_review_or_send_state")
        sent = [{"batch_date": "2026-12-04", "status": "send_failed"}]
        self.assertEqual(force_replay_block(pending, sent, "2026-12-04"), "existing_send_records")

    def test_unverified_submission_requires_visibility_reconciliation(self):
        draft = {"status": "submitted_unverified"}
        last = {
            "status": "submitted_unverified", "submission_attempted": True,
            "external_posted": False,
        }
        self.assertIn("先核验原帖", reconciliation_error(draft, last, "approved"))
        self.assertIn("不能改记为普通失败", reconciliation_error(draft, last, "send_failed"))
        invisible = {"status": "comment_invisible", "submission_attempted": False, "external_posted": False}
        self.assertIsNone(reconciliation_error({"status": "blocked"}, invisible, "approved"))

    def test_attempt_phase_records_count_once_for_quota(self):
        records = [{
            "attempt_id": "a1", "date": "2026-12-04", "status": "submitted_unverified",
            "submission_attempted": True,
        }, {
            "attempt_id": "a1", "date": "2026-12-04", "status": "submission_unknown",
            "submission_attempted": True,
        }]
        self.assertEqual(len(attempts_on(records, "2026-12-04")), 1)

    def test_click_timeout_is_saved_as_unknown_and_blocks_retry(self):
        class TimeoutAdapter:
            def process(self, draft, on_phase=None, **kwargs):
                self.assert_status = draft["status"]
                on_phase("before_submit")
                on_phase("after_submit")
                raise TimeoutError("response timeout")

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            drafts_path = root / "out/2026-12-04-drafts.json"
            save_json(drafts_path, {"date": "2026-12-04", "drafts": [{
                "id": "d1", "post_id": "p1", "post_title": "帖子",
                "post_url": "https://example.invalid/p1", "status": "approved",
                "selected_variant": 0, "variants": [{"text": "评论"}],
                "image_decision": {"should_attach": False}, "external_posted": False,
            }]})
            args = SimpleNamespace(
                drafts="out/2026-12-04-drafts.json", mode="browser", account="main",
                limit=1, confirm=True, without_image=True,
            )
            adapter = TimeoutAdapter()
            with patch("send_comments.ROOT", root), \
                    patch("send_comments.get_adapter", return_value=adapter), \
                    patch("send_comments.select_account", return_value=(self.account, [])), \
                    patch("send_comments.refresh_report"):
                process_sends(args)
            saved = load_json(drafts_path, {})["drafts"][0]
            records = [json.loads(line) for line in (root / "state/sent_log.jsonl").read_text().splitlines()]
        self.assertEqual(adapter.assert_status, "approved")
        self.assertEqual(saved["status"], "submission_unknown")
        self.assertTrue(saved["last_send_result"]["submission_attempted"])
        self.assertEqual(records[-1]["status"], "submission_unknown")
        self.assertTrue(records[-1]["submission_attempted"])
        self.assertEqual(len(attempts_on(records, records[-1]["date"])), 1)
        self.assertEqual(post_reentry_block(records, saved), "post_submission_requires_reconciliation")

    def test_single_account_is_usable_but_rotation_is_explicitly_unavailable(self):
        single = {"accounts": [dict(self.account, id="main", daily_limit=2)]}
        strategy = dict(self.strategy, daily_external_post_limit=5, minimum_interval_minutes=0)
        selected, reasons = select_account("auto", strategy, [], self.now, single)
        self.assertEqual((selected["id"], reasons), ("main", []))
        status = account_pool_status(single, strategy, [], self.now)
        self.assertEqual(status["mode"], "single_account")
        self.assertEqual(status["warning"], "single_account_no_rotation")
        self.assertFalse(status["rotation_available"])
        double = {"accounts": single["accounts"] + [dict(self.account, id="second", daily_limit=2)]}
        rotated = account_pool_status(double, strategy, [], self.now)
        self.assertEqual(rotated["mode"], "rotation")
        self.assertTrue(rotated["rotation_available"])

    def test_duplicate_login_state_or_author_id_cannot_form_rotation_pool(self):
        accounts = {"accounts": [
            dict(self.account, id="a", storage_state="secrets/shared.json", xhs_author_id="same-author"),
            dict(self.account, id="b", storage_state="secrets/shared.json", xhs_author_id="same-author"),
        ]}
        strategy = dict(self.strategy, daily_external_post_limit=5, minimum_interval_minutes=0)
        selected, reasons = select_account("auto", strategy, [], self.now, accounts)
        self.assertIsNone(selected)
        self.assertEqual(reasons, ["no_available_account"])
        status = account_pool_status(accounts, strategy, [], self.now)
        self.assertFalse(status["rotation_configured"])
        self.assertEqual(status["configuration_warnings"]["a"], [
            "duplicate_storage_state", "duplicate_xhs_author_id",
        ])

    def test_account_identity_and_expiry_are_checked_before_posting(self):
        class ProfileLocator:
            def __init__(self, href):
                self.href = href
                self.first = self

            def get_attribute(self, name):
                return self.href

        class FakePage:
            def __init__(self, href, body=""):
                self.href = href
                self.body = body

            def goto(self, *args, **kwargs):
                return None

            def content(self):
                return self.body

            def locator(self, selector):
                return ProfileLocator(self.href)

        browser = {
            "auth_check_url": "https://www.xiaohongshu.com", "auth_words": ["请先登录"],
            "selectors": {"current_account_profile": "#profile"},
        }
        account = dict(self.account, xhs_author_id="author-a")
        page = FakePage("/user/profile/author-a")
        self.assertEqual(verify_account_identity(page, account, browser), "author-a")
        with self.assertRaises(AccountAuthError) as mismatch:
            verify_account_identity(FakePage("/user/profile/author-b"), account, browser)
        self.assertEqual(mismatch.exception.code, "account_identity_mismatch")
        with self.assertRaises(AccountAuthError) as expired:
            verify_account_identity(FakePage("", "请先登录"), account, browser)
        self.assertEqual(expired.exception.code, "auth_expired")

    def test_auth_failure_is_logged_disables_account_and_can_be_reapproved_after_fix(self):
        class AuthAdapter:
            def process(self, draft, **kwargs):
                raise AccountAuthError("auth_expired", "登录态已失效")

        account = dict(self.account, xhs_author_id="author-a")
        accounts_data = {"accounts": [account]}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            drafts_path = root / "out/2026-12-04-drafts.json"
            save_json(drafts_path, {"date": "2026-12-04", "drafts": [{
                "id": "d1", "post_id": "p1", "post_title": "帖子",
                "post_url": "https://example.invalid/p1", "status": "approved",
                "selected_variant": 0, "variants": [{"text": "评论"}],
                "image_decision": {"should_attach": False}, "external_posted": False,
            }]})
            args = SimpleNamespace(
                drafts="out/2026-12-04-drafts.json", mode="browser", account="main",
                limit=1, confirm=True, without_image=True,
            )
            with patch("send_comments.ROOT", root), \
                    patch("send_comments.get_adapter", return_value=AuthAdapter()), \
                    patch("send_comments.select_account", return_value=(account, [])), \
                    patch("send_comments.load_accounts", return_value=accounts_data), \
                    patch("send_comments.refresh_report"):
                process_sends(args)
            saved = load_json(drafts_path, {})["drafts"][0]
            saved_account = load_json(root / "config/accounts.local.json", {})["accounts"][0]
        self.assertEqual(saved["status"], "auth_expired")
        self.assertFalse(saved["last_send_result"]["submission_attempted"])
        self.assertFalse(saved_account["enabled"])
        self.assertEqual(saved_account["health"], "auth_expired")
        self.assertIsNone(reconciliation_error(saved, saved["last_send_result"], "approved"))


if __name__ == "__main__":
    unittest.main()
