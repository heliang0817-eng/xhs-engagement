import copy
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

from comment_generator import (
    CommentGenerationError, build_prompt, call_openai_compatible,
    content_cache_key, naturalness_flags, resolve_comments, select_product_point,
    validate_result,
)
from discover import discover
from draft import make_drafts
from lib.state import load_json
from semantic import resolve_semantic


class CommentGeneratorTest(unittest.TestCase):
    def setUp(self):
        self.posts = load_json(ROOT / "data/sample_posts.json", [])
        self.keywords = load_json(ROOT / "config/keywords.json", {})
        self.strategy = load_json(ROOT / "config/strategy.json", {})
        self.product = load_json(ROOT / "config/product_points.json", {})
        self.content = load_json(ROOT / "config/content_strategy.json", {})
        semantic, _ = resolve_semantic(self.posts, "file", "data/semantic_results.sample.json")
        self.selected, _ = discover(
            self.posts, self.keywords, set(), date(2026, 12, 4), semantic_by_id=semantic,
        )
        self.by_id = {post["id"]: post for post in self.selected}
        self.fixture = load_json(ROOT / "data/comment_results.sample.json", {})

    def test_synthetic_fixture_generates_eight_grounded_natural_drafts(self):
        generated, metadata = resolve_comments(
            self.selected, self.product, self.strategy, self.content, "file",
            "data/comment_results.sample.json", ROOT,
        )
        self.assertEqual(metadata["generated_count"], 8)
        self.assertEqual(metadata["fallback_count"], 0)
        self.assertEqual(metadata["errors"], [])
        with tempfile.TemporaryDirectory() as temp:
            drafts = make_drafts(
                {"selected": self.selected}, self.strategy, self.product, temp,
                "2026-12-04", self.content, generated,
            )
        self.assertTrue(all(item["status"] == "pending_review" for item in drafts))
        self.assertTrue(all(item["content_generation"]["source"] == "synthetic_fixture" for item in drafts))
        self.assertTrue(all(variant["used_evidence"] for item in drafts for variant in item["variants"]))
        self.assertTrue(all(not item["external_posted"] for item in drafts))

    def test_routing_uses_context_not_first_point_for_every_post(self):
        self.assertEqual(
            select_product_point(self.by_id["demo-014"], self.product, self.content)["id"],
            "narration-translation-follow-reading",
        )
        self.assertEqual(
            select_product_point(self.by_id["demo-003"], self.product, self.content)["id"],
            "reading-motivation-system",
        )
        self.assertNotEqual(
            self.fixture["demo-014"]["variants"][0]["text"],
            self.fixture["demo-013"]["variants"][0]["text"],
        )

    def test_ai_tone_fabrication_and_unsupported_claims_are_rejected(self):
        post = self.by_id["demo-014"]
        point = select_product_point(post, self.product, self.content)
        for bad_text in (
            "首先，别急着整页跟读。奇奇学 TappReading 有精讲和跟读，可以先挑一句试试。",
            "我家孩子用了奇奇学 TappReading 以后愿意开口了，你也可以试试它的跟读练习。",
            "奇奇学 TappReading 的 AI 精准纠音能帮孩子开口，每页都可以跟着练一句。",
        ):
            result = copy.deepcopy(self.fixture["demo-014"])
            result["variants"][0]["text"] = bad_text
            with self.assertRaises(CommentGenerationError):
                validate_result(result, post, point, self.strategy, self.content)

    def test_non_verbatim_comment_evidence_and_similar_variants_are_rejected(self):
        post = self.by_id["demo-014"]
        point = select_product_point(post, self.product, self.content)
        result = copy.deepcopy(self.fixture["demo-014"])
        result["variants"][0]["used_evidence"] = ["模型编造的原文"]
        with self.assertRaises(CommentGenerationError):
            validate_result(result, post, point, self.strategy, self.content)
        result = copy.deepcopy(self.fixture["demo-014"])
        for variant in result["variants"]:
            variant["text"] = "每页不开口就先只挑一句听熟再读，奇奇学 TappReading 的精讲和跟读可以作为一个选择。"
            variant["used_evidence"] = ["每页都不开口"]
        with self.assertRaises(CommentGenerationError):
            validate_result(result, post, point, self.strategy, self.content)

    def test_review_only_point_requires_attribution(self):
        post = {"title": "牛津树动画太多怎么办", "content": "孩子只看动画，不读书。"}
        point = next(point for point in self.product["points"] if point["id"] == "clean-reading-experience")
        texts = [
            "部分 App Store 评价提到奇奇学 TappReading 的动画干扰比较少，孩子只看动画时可以对比一下这种阅读方式。",
            "孩子只盯着动画，可以把阅读和游戏分开看看。部分 App Store 评价提到奇奇学 TappReading 比较简洁，接近纸书阅读。",
            "想减少动画吸引的话，部分 App Store 评价提到奇奇学 TappReading 的界面比较干净，是否适合还得让孩子试试。",
        ]
        result = {"point_id": point["id"], "variants": [
            {"style": style, "text": text, "used_evidence": ["动画"]}
            for style, text in zip(("resonance", "breakdown", "light_suggestion"), texts)
        ]}
        validated = validate_result(result, post, point, self.strategy, self.content)
        self.assertEqual(len(validated["variants"]), 3)
        bad = copy.deepcopy(result)
        bad["variants"][0]["text"] = "奇奇学 TappReading 的界面简洁、动画少，孩子只看动画时可以试一下这种阅读方式。"
        with self.assertRaises(CommentGenerationError):
            validate_result(bad, post, point, self.strategy, self.content)

    def test_content_openai_request_and_cache_key(self):
        post = self.by_id["demo-014"]
        point = select_product_point(post, self.product, self.content)
        response_payload = {"choices": [{"message": {"content": json.dumps(self.fixture["demo-014"], ensure_ascii=False)}}]}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(response_payload, ensure_ascii=False).encode("utf-8")

        with patch("urllib.request.urlopen", return_value=FakeResponse()) as mocked:
            result = call_openai_compatible(
                post, point, self.product, self.strategy, self.content,
                "https://provider.invalid/v1", "test-key", "test-model",
            )
        self.assertEqual(result["point_id"], point["id"])
        request = mocked.call_args.args[0]
        request_payload = json.loads(request.data.decode("utf-8"))
        self.assertIn("不像广告或 AI 总结", request_payload["messages"][0]["content"])
        self.assertNotIn("test-key", request.data.decode("utf-8"))
        first = content_cache_key(post, point, "m1", self.content)
        self.assertNotEqual(first, content_cache_key(post, point, "m2", self.content))
        self.assertNotEqual(first, content_cache_key(dict(post, content="新内容"), point, "m1", self.content))

    def test_auto_without_model_config_falls_back_without_network(self):
        empty = {key: "" for key in (
            "CONTENT_API_BASE", "CONTENT_API_KEY", "CONTENT_MODEL",
            "SEMANTIC_API_BASE", "SEMANTIC_API_KEY", "SEMANTIC_MODEL",
        )}
        with patch.dict(os.environ, empty), patch("urllib.request.urlopen") as mocked:
            results, metadata = resolve_comments(
                self.selected[:1], self.product, self.strategy, self.content, "auto", root=ROOT,
            )
        self.assertEqual(results, {})
        self.assertEqual(metadata["fallback_reason"], "missing_content_model_config")
        self.assertEqual(metadata["fallback_count"], 1)
        mocked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
