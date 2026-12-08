import json
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ui"))

from serve import (
    AUTO_SEND_CONFIRM_TEXT, Handler, REPORT_NAME, UI_ROOT, accounts_payload,
    apply_review_action, demo_payload, ops_payload, parse_markdown,
    report_payload, run_payload, save_settings_edits, set_auto_send, settings_payload,
    validate_edit_value, EDITABLE_FIELDS,
)


class UiPrototypeTest(unittest.TestCase):
    def test_demo_payload_reuses_real_pipeline_and_is_explicitly_synthetic(self):
        payload = demo_payload()
        self.assertTrue(payload["synthetic"])
        self.assertIsInstance(payload["daily_external_post_limit"], int)
        self.assertGreaterEqual(payload["daily_external_post_limit"], 0)
        self.assertEqual(len(payload["drafts"]), 8)
        self.assertTrue(all(draft["content_generation"]["source"] == "synthetic_fixture" for draft in payload["drafts"]))
        self.assertTrue(all(draft["analysis_basis"]["evidence"] for draft in payload["drafts"]))

    def test_ops_payload_is_read_only_and_report_names_are_whitelisted(self):
        payload = ops_payload()
        self.assertTrue(payload["read_only"])
        self.assertIn("last", payload)
        self.assertIn("runs", payload)
        self.assertIn("schedule", payload)
        self.assertTrue(all(REPORT_NAME.match(item["name"]) for item in payload["reports"]))
        self.assertTrue(all(item["url"].startswith("/reports/") for item in payload["reports"]))

    @staticmethod
    def local_automation_flags():
        """当前本地自动化开关（与配置文件一致，不锁死具体值）。"""
        path = ROOT / "config/automation.local.json"
        local = json.loads(path.read_text()) if path.exists() else {}
        return local.get("enabled", False), local.get("auto_submit", False)

    def test_accounts_payload_is_masked_and_reflects_automation_state(self):
        payload = accounts_payload()
        raw = json.dumps(payload, ensure_ascii=False)
        self.assertTrue(payload["read_only"])
        self.assertNotIn("cookies", raw)
        self.assertNotIn("xhs_author_id", raw)
        enabled, auto_submit = self.local_automation_flags()
        self.assertEqual(payload["automation"]["enabled"], enabled)
        self.assertEqual(payload["automation"]["auto_submit"], auto_submit)
        self.assertEqual(payload["automation"]["configured"], (ROOT / "config/automation.local.json").is_file())
        self.assertIn("pool", payload)
        self.assertIn("send_records", payload)

    def test_report_payload_is_structured_and_keeps_raw_markdown(self):
        blocks = parse_markdown("# 标题\n> 提示\n- 一级\n  - 二级\n**加粗**\n")
        self.assertEqual([block["type"] for block in blocks], ["heading", "quote", "item", "item", "paragraph"])
        self.assertEqual(blocks[1]["text"], "提示")
        self.assertEqual(blocks[3]["depth"], 1)
        self.assertIn("**加粗**", blocks[4]["text"])
        reports = ops_payload()["reports"]
        if reports:
            payload = report_payload(reports[0]["name"])
            self.assertTrue(payload["read_only"])
            self.assertTrue(payload["blocks"])
            view = payload["view"]
            self.assertEqual(len(view["kpis"]), 4)
            self.assertTrue(view["drafts"])
            self.assertTrue(all(item["variants"] for item in view["drafts"]))
            self.assertIn("pipeline", view)
            self.assertEqual(len(view["review_kpis"]), 4)
            self.assertTrue(all(item["image_summary"] for item in view["drafts"]))
            self.assertRegex(payload["raw_url"], r"^/reports/\d{4}-\d{2}-\d{2}-(?:report|review)\.md$")
        with self.assertRaises(ValueError):
            report_payload("../../config/keywords.json")

    def test_settings_payload_is_controlled_editable_and_masked(self):
        payload = settings_payload()
        raw = json.dumps(payload, ensure_ascii=False)
        self.assertFalse(payload["read_only"])
        self.assertIn("白名单", payload["editable_note"])
        self.assertIn("safety", [item["id"] for item in payload["sections"]])
        self.assertTrue(all(item["items"] for item in payload["sections"]))
        self.assertNotIn("cookies", raw)
        self.assertNotIn("storage_state", raw)
        safety = next(item for item in payload["sections"] if item["id"] == "safety")
        enabled, _ = self.local_automation_flags()
        self.assertEqual(safety["items"][0]["value"], "开启" if enabled else "关闭")
        automation_section = next(item for item in payload["sections"] if item["id"] == "automation")
        switch = next(item for item in automation_section["items"] if item["label"] == "自动发送开关")
        expected = "开启" if enabled and payload["auto_send_enabled"] else "关闭"
        self.assertEqual(switch["value"], expected)
        self.assertEqual(payload["auto_send_enabled"], enabled)

    def test_settings_expose_only_whitelisted_editable_fields(self):
        payload = settings_payload()
        self.assertFalse(payload["read_only"])
        editable = [item for section in payload["sections"] for item in section["items"] if item.get("editable")]
        self.assertEqual(payload["editable_count"], len(editable))
        self.assertTrue(editable)
        self.assertTrue(all(item["config_file"] in EDITABLE_FIELDS for item in editable))
        self.assertTrue(all("edit_value" in item for item in editable))
        review = next(item for item in editable if item["label"] == "每日复核上限")
        self.assertIsInstance(review["edit_value"], int)
        limit = next(item for item in editable if item["label"] == "全局外发额度")
        self.assertEqual(limit["config_file"], "strategy.json")
        self.assertIsInstance(limit["edit_value"], int)
        run_time = next(item for item in editable if item["label"] == "每日运转时间")
        self.assertEqual(run_time["config_file"], "automation.local.json")
        self.assertFalse(any(item["label"] in {"全自动总开关", "自动提交", "自动发送开关", "账号模式"} and item.get("editable") for item in editable))
        self.assertIn("automation", [item["id"] for item in payload["sections"]])
        self.assertIn("auto_send_enabled", payload)

    def test_edit_validation_rejects_bad_values(self):
        rule = EDITABLE_FIELDS["keywords.json"]["daily_review_limit"]
        self.assertEqual(validate_edit_value(12, rule), 12)
        for bad in (0, 999, True, "8"):
            with self.assertRaises(ValueError):
                validate_edit_value(bad, rule)
        list_rule = EDITABLE_FIELDS["discovery.json"]["queries"]
        self.assertEqual(validate_edit_value([" 牛津树 ", "牛津树"], list_rule), ["牛津树"])
        with self.assertRaises(ValueError):
            validate_edit_value(["x" * 100], list_rule)

    def test_save_settings_writes_backup_and_rolls_back_on_test_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "tests").mkdir()
            original = {"daily_review_limit": 8, "version": 6}
            (root / "config/keywords.json").write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
            with patch("serve.ROOT", root), patch("serve.subprocess.run") as run:
                run.return_value.returncode = 0
                run.return_value.stderr = "Ran 1 test in 0.1s\nOK\n"
                result = save_settings_edits({"每日复核上限": 9})
                self.assertTrue(result["ok"])
                self.assertEqual(json.loads((root / "config/keywords.json").read_text())["daily_review_limit"], 9)
                self.assertTrue(list((root / ".settings-backups").glob("keywords.json.*.json")))
                run.return_value.returncode = 1
                run.return_value.stderr = "FAILED"
                with self.assertRaises(RuntimeError):
                    save_settings_edits({"每日复核上限": 10})
                self.assertEqual(json.loads((root / "config/keywords.json").read_text())["daily_review_limit"], 9)

    def test_global_external_limit_is_editable_but_bounded(self):
        rule = EDITABLE_FIELDS["strategy.json"]["daily_external_post_limit"]
        self.assertEqual(validate_edit_value(5, rule), 5)
        self.assertEqual(validate_edit_value(0, rule), 0)
        for bad in (-1, 21, True, "5"):
            with self.assertRaises(ValueError):
                validate_edit_value(bad, rule)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "tests").mkdir()
            original = {"daily_external_post_limit": 5, "browser": {"auto_submit": False}, "banned_terms": ["保证"]}
            (root / "config/strategy.json").write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
            with patch("serve.ROOT", root), patch("serve.subprocess.run") as run:
                run.return_value.returncode = 0
                run.return_value.stderr = "OK\n"
                result = save_settings_edits({"全局外发额度": 3})
                self.assertTrue(result["ok"])
                self.assertIn("strategy.json:daily_external_post_limit", result["changed_fields"])
                saved = json.loads((root / "config/strategy.json").read_text())
                self.assertEqual(saved["daily_external_post_limit"], 3)
                self.assertFalse(saved["browser"]["auto_submit"])
                self.assertEqual(saved["banned_terms"], ["保证"])

    def test_daily_run_time_is_whitelisted_and_time_validated(self):
        rule = EDITABLE_FIELDS["automation.local.json"]["daily_run_time"]
        self.assertEqual(validate_edit_value("09:30", rule), "09:30")
        self.assertEqual(validate_edit_value("00:00", rule), "00:00")
        self.assertEqual(validate_edit_value("23:59", rule), "23:59")
        for bad in ("9:30", "24:00", "09:60", "0930", "", 930, None):
            with self.assertRaises(ValueError):
                validate_edit_value(bad, rule)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "tests").mkdir()
            (root / "config/automation.example.json").write_text(json.dumps({"enabled": False, "auto_submit": False, "daily_run_time": "09:00"}), encoding="utf-8")
            with patch("serve.ROOT", root), patch("serve.subprocess.run") as run:
                run.return_value.returncode = 0
                run.return_value.stderr = "OK\n"
                result = save_settings_edits({"每日运转时间": "08:15"})
                self.assertTrue(result["ok"])
                saved = json.loads((root / "config/automation.local.json").read_text())
                self.assertEqual(saved["daily_run_time"], "08:15")
                self.assertFalse(saved["enabled"])
                self.assertFalse(saved["auto_submit"])

    def test_auto_send_toggle_requires_confirm_defaults_off_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "tests").mkdir()
            (root / "config/automation.example.json").write_text(json.dumps({"enabled": False, "auto_submit": False, "daily_run_time": "09:00"}), encoding="utf-8")
            with patch("serve.ROOT", root), patch("serve.subprocess.run") as run:
                run.return_value.returncode = 0
                run.return_value.stderr = "OK\n"
                with self.assertRaises(ValueError):
                    set_auto_send(True, "随便输入")
                self.assertFalse((root / "config/automation.local.json").exists())
                result = set_auto_send(True, AUTO_SEND_CONFIRM_TEXT)
                self.assertTrue(result["ok"])
                self.assertTrue(result["auto_send_enabled"])
                saved = json.loads((root / "config/automation.local.json").read_text())
                self.assertTrue(saved["enabled"])
                self.assertTrue(saved["auto_submit"])
                result = set_auto_send(False)
                self.assertFalse(result["auto_send_enabled"])
                saved = json.loads((root / "config/automation.local.json").read_text())
                self.assertFalse(saved["enabled"])
                self.assertFalse(saved["auto_submit"])
            run.return_value.returncode = 1
            run.return_value.stderr = "FAILED\n"
            with patch("serve.ROOT", root), patch("serve.subprocess.run", return_value=run.return_value):
                with self.assertRaises(RuntimeError):
                    set_auto_send(True, AUTO_SEND_CONFIRM_TEXT)
                saved = json.loads((root / "config/automation.local.json").read_text())
                self.assertFalse(saved["enabled"])
                (root / "config/automation.local.json").unlink()
                with self.assertRaises(RuntimeError):
                    set_auto_send(True, AUTO_SEND_CONFIRM_TEXT)
                self.assertFalse((root / "config/automation.local.json").exists())

    def test_run_payload_serves_latest_real_batch_or_flags_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "out").mkdir()
            (root / "config").mkdir()
            (root / "config/strategy.json").write_text(json.dumps({"daily_external_post_limit": 5}), encoding="utf-8")
            with patch("serve.ROOT", root):
                with self.assertRaises(FileNotFoundError):
                    run_payload()
                discovered = {"selected": [{"id": "p1"}], "rejected": [{"id": "p2"}], "review_queue": [],
                              "semantic_metadata": {"semantic_count": 1}, "collection_metadata": {"status": "completed_partial"}}
                drafts = {"drafts": [{"id": "d1", "status": "needs_copy_edit"}], "content_metadata": {"generated_count": 0}}
                (root / "out/2026-12-05-discovered.json").write_text(json.dumps(discovered), encoding="utf-8")
                (root / "out/2026-12-05-drafts.json").write_text(json.dumps(drafts), encoding="utf-8")
                (root / "out/2026-12-01-drafts.json").write_text(json.dumps({"drafts": []}), encoding="utf-8")
                payload = run_payload()
                self.assertEqual(payload["date"], "2026-12-05")
                self.assertFalse(payload["synthetic"])
                self.assertEqual(payload["source"], "collected")
                self.assertEqual(payload["drafts"][0]["id"], "d1")
                self.assertEqual(payload["selected"][0]["id"], "p1")
                self.assertEqual(payload["daily_external_post_limit"], 5)
        batch = run_payload()
        latest_with_drafts = None
        for path in sorted((ROOT / "out").glob("*-drafts.json"), reverse=True):
            drafts_data = json.loads(path.read_text(encoding="utf-8"))
            if drafts_data.get("drafts"):
                latest_with_drafts = path.name[:10]
                break
        if latest_with_drafts:
            self.assertEqual(batch["date"], latest_with_drafts)
        self.assertFalse(batch["synthetic"])

    def test_review_action_writes_real_batch_and_validates_requests(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "out").mkdir()
            (root / "config").mkdir()
            (root / "config/strategy.json").write_text("{}", encoding="utf-8")
            (root / "config/content_strategy.json").write_text("{}", encoding="utf-8")
            draft = {"id": "d1", "status": "pending_review", "post_title": "测试原帖",
                     "post_url": "https://www.xiaohongshu.com/explore/test",
                     "variants": [{"style": "light_suggestion", "text": "原评论", "violations": []}],
                     "selected_variant": 0, "post_content": "原帖", "review_history": [],
                     "pain_point": "general", "priority_score": 0}
            (root / "out/2026-12-05-drafts.json").write_text(json.dumps({"drafts": [draft]}, ensure_ascii=False), encoding="utf-8")
            with patch("serve.ROOT", root):
                for bad in ({"action": "approve"}, {"action": "delete", "draft_id": "d1", "date": "2026-12-05"},
                            {"action": "approve", "draft_id": "d1", "date": "../secrets"},
                            {"action": "edit", "draft_id": "d1", "date": "2026-12-05", "text": ""}):
                    with self.assertRaises(ValueError):
                        apply_review_action(bad)
                with patch("review_queue.validate_selected_variant", return_value=draft["variants"][0]):
                    result = apply_review_action({"action": "approve", "draft_id": "d1", "date": "2026-12-05"})
                    self.assertTrue(result["ok"])
                    self.assertEqual(result["status"], "approved")
                self.assertTrue((root / "out/2026-12-05-review.md").exists())
                self.assertIn("approved", (root / "out/2026-12-05-report.md").read_text())
                self.assertTrue(list((root / ".settings-backups").glob("2026-12-05-drafts.*.json")))
                saved = json.loads((root / "out/2026-12-05-drafts.json").read_text())
                self.assertEqual(saved["drafts"][0]["status"], "approved")
                self.assertEqual(len(saved["drafts"][0]["review_history"]), 1)

    def test_automation_example_defaults_to_manual_send(self):
        example = json.loads((ROOT / "config/automation.example.json").read_text())
        self.assertIs(example.get("enabled"), False)
        self.assertIs(example.get("auto_submit"), False)
        self.assertRegex(str(example.get("daily_run_time", "09:00")), r"^([01]\d|2[0-3]):[0-5]\d$")

    def test_local_service_serves_ui_and_rejects_writes(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(UI_ROOT)))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with urllib.request.urlopen(base + "/", timeout=5) as response:
                self.assertIn("TappReading", response.read().decode("utf-8"))
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            with urllib.request.urlopen(base + "/app.js", timeout=5) as response:
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            with urllib.request.urlopen(base + "/api/demo", timeout=5) as response:
                payload = json.loads(response.read().decode("utf-8"))
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertTrue(payload["synthetic"])
            for endpoint in ("/api/ops", "/api/accounts"):
                with urllib.request.urlopen(base + endpoint, timeout=5) as response:
                    data = json.loads(response.read().decode("utf-8"))
                    self.assertTrue(data["read_only"])
            with urllib.request.urlopen(base + "/api/settings", timeout=5) as response:
                settings = json.loads(response.read().decode("utf-8"))
                self.assertFalse(settings["read_only"])
                self.assertGreater(settings["editable_count"], 0)
            reports = ops_payload()["reports"]
            if reports:
                with urllib.request.urlopen(base + reports[0]["url"], timeout=5) as response:
                    self.assertIn("TappReading", response.read().decode("utf-8"))
                with urllib.request.urlopen(base + "/api/report?file=" + reports[0]["name"], timeout=5) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                    self.assertTrue(payload["blocks"])
            with self.assertRaises(urllib.error.HTTPError) as traversal:
                urllib.request.urlopen(base + "/reports/..%2F..%2Fconfig%2Fkeywords.json", timeout=5)
            self.assertEqual(traversal.exception.code, 404)
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(urllib.request.Request(base + "/api/demo", data=b"{}", method="POST"), timeout=5)
            self.assertEqual(error.exception.code, 405)
            with self.assertRaises(urllib.error.HTTPError) as rejected:
                urllib.request.urlopen(urllib.request.Request(
                    base + "/api/settings",
                    data=json.dumps({"patch": {"全自动总开关": True}}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST",
                ), timeout=5)
            self.assertEqual(rejected.exception.code, 400)
            with self.assertRaises(urllib.error.HTTPError) as bad_action:
                urllib.request.urlopen(urllib.request.Request(
                    base + "/api/automation",
                    data=json.dumps({"action": "restart"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST",
                ), timeout=5)
            self.assertEqual(bad_action.exception.code, 400)
            with self.assertRaises(urllib.error.HTTPError) as missing_confirm:
                urllib.request.urlopen(urllib.request.Request(
                    base + "/api/automation",
                    data=json.dumps({"action": "enable", "confirm": "确认"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST",
                ), timeout=5)
            self.assertEqual(missing_confirm.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
