import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from daily_job import build_commands, execute
from lib.state import append_jsonl, file_lock, load_json, save_json
from report import write_default_report
from schedule_local import build_launchd_plist, render_cron
from send_comments import send_exit_code


class DailyJobTest(unittest.TestCase):
    def args(self, full_auto=True):
        return SimpleNamespace(
            date="2026-12-05", input=None, collect_account="main", sample=False,
            full_auto=full_auto, limit=1, timeout=30, host=False,
            semantic_file="data/host_semantic.local.json", content_file="data/host_comments.local.json",
        )

    def step(self, name, exit_code=0, payload=None):
        return {
            "name": name, "command": ["test"], "exit_code": exit_code,
            "timed_out": False, "payload": payload or {},
        }

    def test_send_exit_codes_distinguish_unknown_failure_and_pending_confirmation(self):
        self.assertEqual(send_exit_code({"statuses": ["submission_unknown"]}), 4)
        self.assertEqual(send_exit_code({"blocked": ["no_available_account"], "statuses": []}), 3)
        self.assertEqual(send_exit_code({"statuses": ["auth_expired"]}), 3)
        self.assertEqual(send_exit_code({"statuses": ["submitted_unverified"]}), 0)
        self.assertEqual(send_exit_code({"statuses": ["confirmed_posted"]}), 0)
        self.assertEqual(send_exit_code(None), 5)

    def test_cross_day_send_appears_in_actual_activity_and_original_batch_reports(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            save_json(root / "out/2026-12-04-discovered.json", {"selected": [], "review_queue": [], "rejected": []})
            save_json(root / "out/2026-12-04-drafts.json", {"drafts": []})
            base = {
                "date": "2026-12-05", "batch_date": "2026-12-04", "attempt_id": "a1",
                "draft_id": "d1", "post_id": "p1", "post_title": "旧帖",
                "post_url": "https://www.xiaohongshu.com/explore/p1", "account_id": "main",
                "comment": "实际评论", "image_asset_id": None, "timestamp": "2026-12-05T09:01:00",
            }
            append_jsonl(root / "state/sent_log.jsonl", {
                **base, "status": "submitted_unverified", "submission_attempted": True,
                "external_posted": False,
            })
            append_jsonl(root / "state/sent_log.jsonl", {
                **base, "timestamp": "2026-12-05T09:02:00", "status": "confirmed_posted",
                "mode": "manual_reconciliation", "submission_attempted": False, "external_posted": True,
            })
            with patch("report.ROOT", root):
                self.assertTrue(write_default_report("2026-12-04"))
                self.assertTrue(write_default_report("2026-12-05"))
            batch = (root / "out/2026-12-04-report.md").read_text()
            today = (root / "out/2026-12-05-report.md").read_text()
        self.assertIn("## 实际发送记录", batch)
        self.assertIn("## 当日实际发送活动（按操作日期）", today)
        self.assertIn("实际提交尝试：1", today)
        self.assertIn("当天确认可见：1", today)
        self.assertIn("实际评论", today)

    def test_full_auto_commands_and_launchd_preview_are_explicit_without_secrets(self):
        args = self.args()
        discovery, sending = build_commands(args)
        self.assertIn("--collect", discovery)
        self.assertIn("--full-auto", sending)
        self.assertIn("--confirm", sending)
        schedule_args = SimpleNamespace(
            time="09:30", collect_account="main", limit=1, timeout=600,
            full_auto=True, sample=False, input=None,
        )
        plist = build_launchd_plist(schedule_args)
        self.assertEqual(plist["StartCalendarInterval"], {"Hour": 9, "Minute": 30})
        self.assertFalse(plist["RunAtLoad"])
        self.assertIn("--full-auto", plist["ProgramArguments"])
        self.assertEqual(set(plist["EnvironmentVariables"]), {"PATH"})
        serialized = json.dumps(plist)
        self.assertNotIn("API_KEY", serialized)
        self.assertIn("30 9 * * *", render_cron(schedule_args))

    def test_host_mode_passes_result_files_without_requiring_api_keys(self):
        args = self.args()
        args.host = True
        discovery, _ = build_commands(args)
        self.assertIn("host", discovery)
        self.assertIn("data/host_semantic.local.json", discovery)
        self.assertIn("data/host_comments.local.json", discovery)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch("daily_job.ROOT", root), patch.dict(os.environ, {}, clear=True), \
                    patch("daily_job.run_step", side_effect=[
                        self.step("discover_and_draft"), self.step("full_auto_send"),
                    ]) as run, patch("daily_job.write_default_report"):
                code = execute(args)
        self.assertEqual(code, 0)
        self.assertEqual(run.call_count, 2)

    def test_send_timeout_uses_configured_timeout_exit_code(self):
        args = self.args()
        sending = self.step("full_auto_send")
        sending["timed_out"] = True
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch("daily_job.ROOT", root), patch.dict(os.environ, {"CONTENT_API_KEY": "test"}), \
                    patch("daily_job.run_step", side_effect=[self.step("discover_and_draft"), sending]), \
                    patch("daily_job.write_default_report"):
                code = execute(args)
            state = load_json(root / "state/daily_job_last.json", {})
        self.assertEqual(code, 5)
        self.assertEqual(state["status"], "send_timeout")

    def test_daily_job_runs_discovery_then_full_auto_send_and_refreshes_report(self):
        args = self.args()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch("daily_job.ROOT", root), patch.dict(os.environ, {"CONTENT_API_KEY": "test"}), \
                    patch("daily_job.run_step", side_effect=[
                        self.step("discover_and_draft"), self.step("full_auto_send"),
                    ]) as run, patch("daily_job.write_default_report") as report:
                code = execute(args)
            state = load_json(root / "state/daily_job_last.json", {})
        self.assertEqual(code, 0)
        self.assertEqual(run.call_count, 2)
        report.assert_called_once_with("2026-12-05")
        self.assertEqual(state["status"], "completed")
        self.assertEqual(len(state["steps"]), 2)

    def test_collection_failure_stops_before_send_and_notifies(self):
        args = self.args()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch("daily_job.ROOT", root), patch.dict(os.environ, {"CONTENT_API_KEY": "test"}), \
                    patch("daily_job.run_step", return_value=self.step("discover_and_draft", 2)) as run, \
                    patch("daily_job.notify_local") as notify:
                code = execute(args)
            state = load_json(root / "state/daily_job_last.json", {})
        self.assertEqual(code, 2)
        self.assertEqual(run.call_count, 1)
        notify.assert_called_once()
        self.assertEqual(state["status"], "collection_or_generation_failed")

    def test_submission_unknown_has_dedicated_status_and_exit_code(self):
        args = self.args()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch("daily_job.ROOT", root), patch.dict(os.environ, {"CONTENT_API_KEY": "test"}), \
                    patch("daily_job.run_step", side_effect=[
                        self.step("discover_and_draft"), self.step("full_auto_send", 4),
                    ]), patch("daily_job.write_default_report"), patch("daily_job.notify_local") as notify:
                code = execute(args)
            state = load_json(root / "state/daily_job_last.json", {})
        self.assertEqual(code, 4)
        self.assertEqual(state["status"], "submission_unknown_requires_reconciliation")
        notify.assert_called_once()

    def test_draft_only_job_marks_awaiting_review_without_sending(self):
        args = self.args(full_auto=False)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            save_json(root / "out/2026-12-05-drafts.json", {"drafts": [{"status": "pending_review"}]})
            with patch("daily_job.ROOT", root), \
                    patch("daily_job.run_step", return_value=self.step("discover_and_draft")) as run, \
                    patch("daily_job.write_default_report"):
                code = execute(args)
            state = load_json(root / "state/daily_job_last.json", {})
        self.assertEqual(code, 0)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(state["status"], "awaiting_review")
        self.assertEqual(state["pending_review"], 1)

    def test_overlapping_daily_job_exits_without_running_again(self):
        args = self.args(full_auto=False)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with file_lock(root / "state/daily_job.lock"):
                with patch("daily_job.ROOT", root), patch("daily_job.run_step") as run:
                    code = execute(args)
        self.assertEqual(code, 0)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
