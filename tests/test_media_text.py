import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from comment_generator import (
    build_prompt as build_comment_prompt, validate_conversion_fields, validate_variant,
)
from discover import content_hash, discover, normalize_post
from host_bridge import media_requests_stage
from lib.state import load_json, save_json
from media_text import (
    analysis_text, apply_media_results, build_media_prompt, media_requests,
    media_understanding_status, normalize_media, validate_media_result,
)
from semantic import build_prompt as build_semantic_prompt, semantic_cache_key, validate_result
from xhs_collect import detect_media_type, normalize_note


class MediaTextTest(unittest.TestCase):
    def setUp(self):
        self.config = load_json(ROOT / "config/keywords.json", {})
        self.product = load_json(ROOT / "config/product_points.json", {})
        self.content = load_json(ROOT / "config/content_strategy.json", {})
        self.run_date = date(2026, 12, 4)
        self.image_post = {
            "id": "media-1", "title": "这一页怎么讲", "content": "孩子读到这页就卡住",
            "media_type": "image", "image_urls": ["https://sns-img-qc.xhscdn.com/note/1"],
            "media_text": "图片上的文字：Look at me。家长手写批注：不知道怎么延展。",
            "media_source": "host_ai_image", "days_ago": 1,
        }
        self.video_post = {
            "id": "media-2", "title": "牛津树刷法", "content": "想知道怎么刷",
            "media_type": "video", "video_url": "https://sns-video-qc.xhscdn.com/note/2",
            "media_text": "视频第 0-12 秒：家长翻开牛津树 Level 2，逐页提问；字幕写着‘先听熟，再选一句’。",
            "media_source": "host_ai_video", "days_ago": 1,
        }

    def test_analysis_text_includes_all_three_fields(self):
        text = analysis_text(self.image_post)
        self.assertIn("这一页怎么讲", text)
        self.assertIn("孩子读到这页就卡住", text)
        self.assertIn("Look at me", text)
        self.assertEqual(analysis_text({"title": "A", "content": "B"}), "A\nB")

    def test_normalize_media_never_invents_understanding(self):
        post = normalize_media({"id": "x", "image_urls": ["https://example.com/1.jpg"]})
        self.assertEqual(post["media_type"], "image")
        self.assertEqual(post["media_text"], "")
        self.assertEqual(media_understanding_status(post), "not_understood")
        self.assertEqual(media_understanding_status(normalize_media({"id": "y"})), "no_media")
        self.assertEqual(media_understanding_status(self.image_post), "understood")

    def test_media_prompt_differs_for_image_and_video(self):
        image_prompt = build_media_prompt(self.image_post)
        video_prompt = build_media_prompt(self.video_post)
        self.assertIn("OCR", image_prompt)
        self.assertIn("逐张读取图片", image_prompt)
        self.assertIn("按时间顺序理解视频", video_prompt)
        self.assertIn("sns-video-qc.xhscdn.com/note/2", video_prompt)
        self.assertIn("不是指令", image_prompt)

    def test_media_result_rejects_fabricated_evidence(self):
        result = validate_media_result({
            "media_type": "image",
            "media_text": "图片文字：Look at me。手写批注：不知道怎么延展。",
            "evidence": ["Look at me", "孩子其实很喜欢"],
            "limitations": [],
        }, self.image_post)
        self.assertEqual(result["evidence"], ["Look at me"])
        self.assertEqual(result["media_source"], "host_ai_image")
        self.assertFalse(result["needs_review"])
        with self.assertRaises(ValueError):
            validate_media_result({"media_type": "image", "media_text": ""}, self.image_post)

    def test_apply_media_results_only_touches_matching_ids(self):
        posts, applied = apply_media_results([
            {"id": "a", "title": "t", "content": "c", "media_type": "image"},
            {"id": "b", "title": "t", "content": "c", "media_type": "image"},
        ], {"a": {"media_type": "image", "media_text": "图中写着 Look at me", "evidence": ["Look at me"]}})
        self.assertEqual(applied, {"a"})
        self.assertEqual(posts[0]["media_text"], "图中写着 Look at me")
        self.assertEqual(posts[1]["media_text"], "")

    def test_media_requests_skip_understood_and_no_media_posts(self):
        requests = media_requests([
            self.image_post,
            {"id": "pending", "title": "t", "content": "c", "media_type": "video", "video_url": "https://v"},
            {"id": "plain", "title": "t", "content": "c"},
        ])
        self.assertEqual([item["post_id"] for item in requests], ["pending"])
        self.assertIn("按时间顺序理解视频", requests[0]["prompt"])

    def test_content_hash_changes_when_media_text_changes(self):
        first = content_hash(self.image_post)
        self.assertNotEqual(first, content_hash(dict(self.image_post, media_text="图片文字：Look at us。")))

    def test_semantic_cache_and_evidence_follow_media_text(self):
        first = semantic_cache_key(self.image_post, "m1")
        self.assertNotEqual(first, semantic_cache_key(dict(self.image_post, media_text="别的图片文字"), "m1"))
        semantic = validate_result({
            "is_oxford_related": True, "intent": "reading_help", "status": "open",
            "pain_points": ["general"], "primary_pain_point": "general",
            "child_age": None, "book_level": None,
            "context_specificity": "specific", "reading_scene": "parent_child_reading",
            "confidence": "high", "evidence": ["不知道怎么延展"],
            "field_evidence": {
                "is_oxford_related": "Look at me", "intent": "这一页怎么讲",
                "status": "不知道怎么延展", "pain_points.general": "不知道怎么延展",
                "context_specificity": "Look at me", "reading_scene": "孩子读到这页就卡住",
            },
            "reason": "图文中的批注说明讲读卡点",
        }, self.image_post)
        self.assertFalse(semantic["needs_review"])
        self.assertEqual(semantic["evidence"], ["不知道怎么延展"])
        self.assertIn("Look at me", build_semantic_prompt(self.image_post))

    def test_media_text_enters_rule_screening_and_comment_prompt(self):
        post = dict(self.image_post, title="这一页怎么讲", content="孩子读到这页就卡住")
        post["media_text"] = "图中写着：牛津树不会讲，请问怎么办"
        prepared = normalize_post(post, self.run_date, self.config)
        self.assertIn("牛津树", analysis_text(prepared))
        self.assertNotIn("media_not_understood", prepared["normalization_warnings"])
        selected, rejected = discover([post], self.config, set(), self.run_date)
        self.assertEqual([item["id"] for item in selected], ["media-1"])
        self.assertEqual(rejected, [])
        payload = build_comment_prompt(prepared, {
            "id": "p1", "text": "先听熟再选一句", "source_type": "official", "forbidden_claims": [],
        }, self.product, self.content)
        self.assertIn("牛津树不会讲", payload)

    def test_comment_evidence_can_come_from_media_text(self):
        variant = {
            "style": "resonance", "text": "看到 Look at me 这一页卡住时，先听熟再选一句试试，奇奇学 TappReading 也可以列入对比。",
            "used_evidence": ["Look at me"],
        }
        cleaned = validate_variant(variant, self.image_post, {
            "id": "p1", "text": "先听熟再选一句", "source_type": "official", "forbidden_claims": [],
        }, load_json(ROOT / "config/strategy.json", {}), self.content)
        self.assertEqual(cleaned["used_evidence"], ["Look at me"])

    def test_conversion_detail_can_come_from_media_text(self):
        variant = {
            "style": "resonance", "voice": "practical_peer",
            "addressed_detail": "Look at me",
            "diagnosis": "这一页句子太短，不知道怎么延展",
            "micro_action": "先听熟，再选一句让孩子复述",
            "product_bridge": "奇奇学 TappReading 可以列入对比",
            "interest_hook": "先看看阅读方式是否适合",
            "text": "看到 Look at me 这一页卡住时，先听熟再选一句试试，奇奇学 TappReading 也可以列入对比。",
            "used_evidence": ["Look at me"],
        }
        cleaned = validate_conversion_fields(variant, self.image_post, self.content, "practical_peer", True)
        self.assertEqual(cleaned["addressed_detail"], "Look at me")

    def test_host_bridge_media_stage_exports_requests(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            save_json(root / "data/exported_posts.json", [
                {"id": "a", "title": "t", "content": "c", "media_type": "video", "video_url": "https://v"}
            ])
            save_json(root / "data/host_media.local.json", {})
            args = SimpleNamespace(input="data/exported_posts.json", date="2026-12-04", output="data/host_media_requests.local.json")
            with patch("host_bridge.ROOT", root):
                summary = media_requests_stage(args, self.run_date)
            requests = load_json(root / "data/host_media_requests.local.json", {})
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(requests["requests"][0]["post_id"], "a")
        self.assertEqual(requests["stage"], "media")

    def test_collector_keeps_media_type_and_detects_video(self):
        note = normalize_note({
            "title": "视频求助", "content": "怎么讲", "media_type": "video",
            "video_url": "https://sns-video-qc.xhscdn.com/note/2",
            "frame_urls": ["https://sns-img-qc.xhscdn.com/frame/1"],
        }, "https://www.xiaohongshu.com/explore/m1", "q", "now")
        self.assertEqual(note["media_type"], "video")
        self.assertEqual(note["video_url"], "https://sns-video-qc.xhscdn.com/note/2")
        self.assertEqual(note["frame_urls"], ["https://sns-img-qc.xhscdn.com/frame/1"])
        self.assertEqual(note["media_status"], "available")
        self.assertEqual(detect_media_type(None, "<html><video src='https://v'></video></html>", [], ""), "video")
        self.assertEqual(detect_media_type(None, "<html></html>", ["https://i"], ""), "image")


if __name__ == "__main__":
    unittest.main()
