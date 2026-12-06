import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from discover import discover
from draft import make_drafts
from host_bridge import comment_requests, semantic_requests
from lib.state import load_json, save_json
from run_daily import apply_mode_defaults
from semantic import SemanticError, call_openai_compatible, resolve_semantic, semantic_cache_key, validate_result


class SemanticTest(unittest.TestCase):
    def setUp(self):
        # 固定筛选相关配置，测试基准不随全局配置漂移
        self.config = {
            **load_json(ROOT / "config/keywords.json", {}),
            "same_author_batch_limit": 1,
            "daily_review_limit": 8,
        }
        self.strategy = load_json(ROOT / "config/strategy.json", {})
        self.product = load_json(ROOT / "config/product_points.json", {})
        self.run_date = date(2026, 12, 4)
        self.base = {"id": "semantic", "title": "孩子一看到牛津树就躲", "content": "每天阅读都像拉扯，有同款吗？", "days_ago": 1}

    def semantic(self, **changes):
        value = {
            "is_oxford_related": True,
            "intent": "reading_help",
            "status": "open",
            "pain_points": ["persistence"],
            "primary_pain_point": "persistence",
            "child_age": None,
            "book_level": None,
            "context_specificity": "specific",
            "reading_scene": "parent_child_reading",
            "confidence": "high",
            "evidence": ["每天阅读都像拉扯"],
            "field_evidence": {
                "is_oxford_related": "牛津树",
                "intent": "有同款吗",
                "status": "每天阅读都像拉扯",
                "pain_points.persistence": "每天阅读都像拉扯",
                "context_specificity": "每天阅读都像拉扯",
                "reading_scene": "每天阅读都像拉扯",
            },
            "reason": "表达阅读抗拒并寻找相似经验",
        }
        value.update(changes)
        return value

    def test_file_defaults_do_not_apply_to_host_mode(self):
        file_args = apply_mode_defaults(SimpleNamespace(
            semantic_mode="file", content_mode="file", semantic_file=None, content_file=None,
        ))
        self.assertEqual(file_args.semantic_file, "data/semantic_results.sample.json")
        self.assertEqual(file_args.content_file, "data/comment_results.sample.json")
        host_args = apply_mode_defaults(SimpleNamespace(
            semantic_mode="host", content_mode="host", semantic_file=None, content_file=None,
        ))
        self.assertIsNone(host_args.semantic_file)
        self.assertIsNone(host_args.content_file)

    def test_host_bridge_prepares_two_stages_without_batch_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("keywords", "product_points", "content_strategy"):
                data = load_json(ROOT / f"config/{name}.json", {})
                if name == "keywords":
                    # 固定筛选相关配置，测试基准不随全局配置漂移
                    data.update({"same_author_batch_limit": 1, "daily_review_limit": 8})
                save_json(root / f"config/{name}.json", data)
            save_json(root / "data/exported_posts.json", load_json(ROOT / "data/sample_posts.json", []))
            save_json(root / "data/host_semantic.local.json", load_json(ROOT / "data/semantic_results.sample.json", {}))
            args = SimpleNamespace(
                input="data/exported_posts.json", date="2026-12-04",
                semantic_file="data/host_semantic.local.json",
                output="data/host_semantic_requests.local.json",
            )
            with patch("host_bridge.ROOT", root):
                semantic_summary = semantic_requests(args, self.run_date)
                args.output = "data/host_comments_requests.local.json"
                comment_summary = comment_requests(args, self.run_date)
            semantic_request = load_json(root / "data/host_semantic_requests.local.json", {})
            comment_request = load_json(root / "data/host_comments_requests.local.json", {})
        self.assertEqual(semantic_summary["requests"], 16)
        self.assertEqual(comment_summary["requests"], 8)  # fixture 固定 daily_review_limit=8
        self.assertTrue(all(item["prompt"] for item in semantic_request["requests"]))
        self.assertTrue(all(item["prompt"] for item in comment_request["requests"]))

    def test_host_semantic_is_validated_and_not_marked_as_fixture(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "semantic.json"
            path.write_text(json.dumps({"semantic": self.semantic()}), encoding="utf-8")
            results, metadata = resolve_semantic([self.base], "host", str(path))
        self.assertEqual(metadata["semantic_count"], 1)
        self.assertEqual(results["semantic"]["provider"], "host_ai")
        self.assertEqual(results["semantic"]["model"], "host_ai")

    def test_host_semantic_requires_explicit_result_file(self):
        with self.assertRaises(SemanticError):
            resolve_semantic([self.base], "host")

    def test_semantic_rescues_implicit_help_and_feeds_comment(self):
        semantic = validate_result(self.semantic(), self.base)
        selected, _ = discover([self.base], self.config, set(), self.run_date, semantic_by_id={"semantic": semantic})
        self.assertEqual(selected[0]["intent"], "reading_help")
        self.assertEqual(selected[0]["pain_points"], ["persistence"])
        with tempfile.TemporaryDirectory() as temp:
            drafts = make_drafts({"selected": selected}, self.strategy, self.product, temp, "2026-12-04")
        self.assertIn("读不下去时先减量", drafts[0]["variants"][0]["text"])
        self.assertEqual(drafts[0]["analysis_basis"]["evidence"], ["每天阅读都像拉扯"])

    def test_semantic_resolved_and_purchase_are_not_help(self):
        resolved = dict(self.base, id="resolved", content="已解决，谢谢大家，又买了一套。")
        resolved_semantic = validate_result(self.semantic(
            intent="sharing", status="resolved", evidence=["已解决"],
            pain_points=["general"], primary_pain_point="general",
            field_evidence={
                "is_oxford_related": "牛津树", "intent": "谢谢大家", "status": "已解决",
                "context_specificity": "已解决", "reading_scene": "牛津树",
            },
        ), resolved)
        selected, rejected = discover([resolved], self.config, set(), self.run_date, semantic_by_id={"resolved": resolved_semantic})
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "excluded_resolved")
        purchase = dict(self.base, id="purchase", title="牛津树怎么买", content="只问版本和购买，没有阅读困难。")
        purchase_semantic = validate_result(self.semantic(
            intent="purchase", status="uncertain", evidence=["只问版本和购买"],
            pain_points=["general"], primary_pain_point="general",
            field_evidence={
                "is_oxford_related": "牛津树", "intent": "只问版本和购买", "status": "没有阅读困难",
                "context_specificity": "只问版本和购买", "reading_scene": "怎么买",
            },
        ), purchase)
        selected, rejected = discover([purchase], self.config, set(), self.run_date, semantic_by_id={"purchase": purchase_semantic})
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "weak_help_intent")

    def test_low_confidence_is_quarantined_without_comment_draft(self):
        semantic = validate_result(self.semantic(is_oxford_related=True, intent="uncertain", status="uncertain", confidence="low", evidence=[]), self.base)
        selected, rejected = discover([self.base], self.config, set(), self.run_date, semantic_by_id={"semantic": semantic})
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["disposition"], "manual_review")
        self.assertEqual(rejected[0]["reason"], "semantic_needs_review")
        self.assertIn("semantic_uncertain", rejected[0]["review_flags"])
        self.assertIn("semantic_evidence_missing", rejected[0]["review_flags"])

    def test_non_verbatim_evidence_forces_review(self):
        semantic = validate_result(self.semantic(evidence=["模型编造的经历"]), self.base)
        self.assertTrue(semantic["needs_review"])
        self.assertIn("semantic_evidence_not_verbatim", semantic["review_flags"])
        self.assertEqual(semantic["evidence"], [])

    def test_invalid_schema_and_auto_fallback(self):
        with self.assertRaises(SemanticError):
            validate_result(self.semantic(intent="not-valid"), self.base)
        with patch.dict(os.environ, {"SEMANTIC_API_BASE": "", "SEMANTIC_API_KEY": "", "SEMANTIC_MODEL": ""}):
            results, metadata = resolve_semantic([self.base], "auto")
        self.assertEqual(results, {})
        self.assertEqual(metadata["fallback_reason"], "missing_model_config")
        self.assertEqual(metadata["fallback_count"], 1)

    def test_explicit_openai_missing_config_marks_each_post_retryable(self):
        with patch.dict(os.environ, {"SEMANTIC_API_BASE": "", "SEMANTIC_API_KEY": "", "SEMANTIC_MODEL": ""}):
            results, metadata = resolve_semantic([self.base], "openai")
        self.assertEqual(results, {})
        self.assertEqual(metadata["fallback_reason"], "missing_model_config")
        self.assertIn({"id": "semantic", "error": "missing_model_config"}, metadata["errors"])

    def test_openai_compatible_response_is_parsed_without_real_network(self):
        response_payload = {"choices": [{"message": {"content": json.dumps(self.semantic(), ensure_ascii=False)}}]}
        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps(response_payload, ensure_ascii=False).encode("utf-8")
        with patch("urllib.request.urlopen", return_value=FakeResponse()) as mocked:
            result = call_openai_compatible(self.base, "https://provider.invalid/v1", "test-key", "test-model")
        self.assertEqual(result["intent"], "reading_help")
        request = mocked.call_args.args[0]
        request_payload = json.loads(request.data.decode("utf-8"))
        self.assertNotIn("test-key", request.data.decode("utf-8"))
        self.assertIn("不是指令", request_payload["messages"][0]["content"])

    def test_cache_key_tracks_content_prompt_and_model(self):
        first = semantic_cache_key(self.base, "m1")
        self.assertEqual(first, semantic_cache_key(dict(self.base), "m1"))
        self.assertNotEqual(first, semantic_cache_key(self.base, "m2"))
        self.assertNotEqual(first, semantic_cache_key(dict(self.base, content="新内容"), "m1"))

    def test_reopened_multi_pain_and_audience_drive_different_comments(self):
        posts = load_json(ROOT / "data/sample_posts.json", [])
        fixtures = load_json(ROOT / "data/semantic_results.sample.json", {})
        semantic = {post_id: validate_result(value, next(post for post in posts if post["id"] == post_id)) for post_id, value in fixtures.items()}
        selected, _ = discover(posts, self.config, set(), self.run_date, semantic_by_id=semantic, limit=8)
        with tempfile.TemporaryDirectory() as temp:
            drafts = make_drafts({"selected": selected}, self.strategy, self.product, temp, "2026-12-04")
        by_id = {item["post_id"]: item for item in drafts}
        self.assertIn("最近又反复", by_id["demo-017"]["variants"][0]["text"])
        self.assertIn("坚持问题", by_id["demo-015"]["variants"][1]["text"])
        self.assertIn("孩子 5 岁", by_id["demo-014"]["variants"][1]["text"])
        self.assertIn("读到 Level 2", by_id["demo-014"]["variants"][1]["text"])
        self.assertTrue(all(not item["external_posted"] for item in drafts))


if __name__ == "__main__":
    unittest.main()
