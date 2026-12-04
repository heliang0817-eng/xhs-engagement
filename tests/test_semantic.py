import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from discover import discover
from draft import make_drafts
from lib.state import load_json
from semantic import SemanticError, call_openai_compatible, resolve_semantic, semantic_cache_key, validate_result


class SemanticTest(unittest.TestCase):
    def setUp(self):
        self.config = load_json(ROOT / "config/keywords.json", {})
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
        semantic = validate_result(self.semantic(is_oxford_related=False, intent="uncertain", status="uncertain", confidence="low", evidence=[]), self.base)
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
        selected, _ = discover(posts, self.config, set(), self.run_date, semantic_by_id=semantic)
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
