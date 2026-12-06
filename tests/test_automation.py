import copy
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from automation import (
    auto_eligibility_issues, full_auto_block, main as automation_main,
    prepare_full_auto_drafts,
)
from discover import discover
from draft import make_drafts
from lib.state import load_json, save_json
from send_comments import process_sends


class AutomationTest(unittest.TestCase):
    def setUp(self):
        self.run_date = date(2026, 12, 4)
        self.keywords = load_json(ROOT / "config/keywords.json", {})
        self.strategy = load_json(ROOT / "config/strategy.json", {})
        self.content_config = load_json(ROOT / "config/content_strategy.json", {})
        self.product = load_json(ROOT / "config/product_points.json", {})
        self.config = load_json(ROOT / "config/automation.example.json", {})
        self.config.update({"enabled": True, "auto_submit": True, "configured": True})
        posts = load_json(ROOT / "data/sample_posts.json", [])
        selected, _ = discover(posts, self.keywords, set(), self.run_date)
        fixtures = load_json(ROOT / "data/comment_results.sample.json", {})
        self.post = next(item for item in selected if item["id"] in fixtures)
        generated = dict(fixtures[self.post["id"]], provider="openai_compatible", model="test-model")
        self.draft = make_drafts(
            {"selected": [self.post]}, self.strategy, self.product, "unused", "2026-12-04",
            self.content_config, {self.post["id"]: generated},
        )[0]
        self.draft["post_url"] = "https://www.xiaohongshu.com/explore/real123"

    def test_full_auto_requires_local_enable_auto_submit_browser_and_confirm(self):
        self.assertEqual(full_auto_block(self.config, "browser", True), [])
        self.assertIn("explicit_confirm_required", full_auto_block(self.config, "browser", False))
        self.assertIn("full_auto_requires_browser_mode", full_auto_block(self.config, "dry_run", True))
        self.assertIn("automation_not_enabled", full_auto_block(dict(self.config, enabled=False), "browser", True))
        self.assertIn("auto_submit_not_enabled", full_auto_block(dict(self.config, auto_submit=False), "browser", True))
        self.assertIn("automation_local_config_missing", full_auto_block(dict(self.config, configured=False), "browser", True))

    def test_prepare_auto_approves_only_real_model_content_and_selects_style(self):
        fixture_draft = copy.deepcopy(self.draft)
        fixture_draft["id"] = "fixture-draft"
        fixture_draft["selected_variant"] = 0
        fixture_draft["content_generation"]["source"] = "synthetic_fixture"
        template = copy.deepcopy(self.draft)
        template["id"] = "template-draft"
        template["status"] = "needs_copy_edit"
        template["risk_checks"]["copy_edit_flags"] = ["template_requires_human_copy_edit"]
        data = {"input_source": "collected", "drafts": [self.draft, fixture_draft, template]}
        summary = prepare_full_auto_drafts(
            data, self.strategy, self.content_config, self.config, max_posts=5,
        )
        self.assertEqual(summary["auto_approved"], [self.draft["id"]])
        self.assertEqual(self.draft["status"], "approved")
        self.assertEqual(self.draft["approval_mode"], "full_auto")
        expected_style = self.config["style_by_pain"][self.draft["pain_point"]]
        self.assertEqual(self.draft["auto_selected_style"], expected_style)
        self.assertEqual(self.draft["variants"][self.draft["selected_variant"]]["style"], expected_style)
        self.assertEqual(self.draft["review_history"][-1]["action"], "auto_approve")
        skipped = {item["draft_id"]: item["reasons"] for item in summary["skipped"]}
        self.assertIn("content_source_not_allowed", skipped["fixture-draft"])
        self.assertIn("template_requires_human_copy_edit", skipped["template-draft"])
        self.assertEqual(fixture_draft["selected_variant"], 0)
        self.assertNotIn("auto_selected_style", fixture_draft)

    def test_sample_source_and_live_photo_are_not_full_auto_eligible(self):
        sample_issues = auto_eligibility_issues(self.draft, {"input_source": "sample"}, self.config)
        self.assertIn("input_source_not_allowed", sample_issues)
        live = copy.deepcopy(self.draft)
        live["image_decision"] = {"asset_type": "live_photo", "publish_mode": "manual_live_photo"}
        self.assertIn("manual_live_photo_required", auto_eligibility_issues(
            live, {"input_source": "collected"}, self.config,
        ))

    def test_full_auto_process_marks_log_and_forces_auto_submit_without_browser(self):
        class AutoAdapter:
            def process(self, draft, strategy, on_phase=None, **kwargs):
                if not strategy["browser"]["auto_submit"]:
                    raise AssertionError("full-auto did not enable auto submit")
                on_phase("before_submit")
                on_phase("after_submit")
                return {
                    "draft_id": draft["id"], "status": "confirmed_posted",
                    "external_posted": True, "submission_attempted": True,
                }

        account = {
            "id": "main", "enabled": True, "health": "ok", "cooldown_until": None,
            "daily_limit": 2, "storage_state": "secrets/main.json", "xhs_author_id": "author-a",
        }
        accounts = {"accounts": [account]}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            save_json(root / "config/strategy.json", dict(self.strategy, daily_external_post_limit=2))
            save_json(root / "config/content_strategy.json", self.content_config)
            save_json(root / "config/automation.local.json", self.config)
            data = {"date": "2026-12-04", "input_source": "collected", "drafts": [self.draft]}
            save_json(root / "out/drafts.json", data)
            args = SimpleNamespace(
                drafts="out/drafts.json", mode="browser", account="auto", limit=1,
                confirm=True, without_image=False, full_auto=True,
            )
            with patch("send_comments.ROOT", root), patch("automation.ROOT", root), \
                    patch("send_comments.get_adapter", return_value=AutoAdapter()), \
                    patch("send_comments.select_account", return_value=(account, [])), \
                    patch("send_comments.load_accounts", return_value=accounts), \
                    patch("send_comments.refresh_report"):
                process_sends(args)
            saved = load_json(root / "out/drafts.json", {})["drafts"][0]
            lines = (root / "state/sent_log.jsonl").read_text().splitlines()
        self.assertEqual(saved["status"], "posted")
        self.assertEqual(saved["review_history"][-1]["action"], "auto_approve")
        self.assertTrue(all(json.loads(line)["full_auto"] for line in lines))

    def test_automation_cli_enable_is_explicit_and_disable_is_immediate(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            save_json(root / "config/automation.example.json", load_json(ROOT / "config/automation.example.json", {}))
            with patch("automation.ROOT", root), patch.object(sys, "argv", ["automation.py", "init"]):
                automation_main()
            with patch("automation.ROOT", root), patch.object(sys, "argv", ["automation.py", "enable"]):
                with self.assertRaises(SystemExit):
                    automation_main()
            with patch("automation.ROOT", root), patch.object(sys, "argv", ["automation.py", "enable", "--auto-submit"]):
                automation_main()
            enabled = load_json(root / "config/automation.local.json", {})
            self.assertTrue(enabled["enabled"] and enabled["auto_submit"])
            with patch("automation.ROOT", root), patch.object(sys, "argv", ["automation.py", "disable"]):
                automation_main()
            disabled = load_json(root / "config/automation.local.json", {})
            self.assertFalse(disabled["enabled"] or disabled["auto_submit"])


if __name__ == "__main__":
    unittest.main()
