import base64
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from image_decision import asset_issues, decide_image, refresh_draft_images
from send_adapter import (
    BrowserAdapter, ManualAdapter, upload_static_image, verify_filled_comment,
)
from validate_assets import validate_library

VALID_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class ImageDecisionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "secrets").mkdir()
        (self.root / "secrets/state.json").write_text("{}", encoding="utf-8")
        self.point = {"id": "narration-translation-follow-reading"}
        self.post = {"pain_point": "follow_reading"}
        self.comment = {"text": "先听熟一句；奇奇学 TappReading 的精讲和跟读可以作为一个选择。"}
        self.config = {
            "version": "image-v2-test",
            "format_priority": ["live_photo", "real_photo"],
            "visual_product_points": [self.point["id"]],
        }

    def tearDown(self):
        self.temp.cleanup()

    def make_asset(self, asset_id, kind, **overrides):
        asset = {
            "id": asset_id,
            "type": kind,
            "source": "phone_camera",
            "authorization_verified": True,
            "privacy_reviewed": True,
            "ai_generated": False,
            "enabled": True,
            "pain_points": ["follow_reading"],
            "product_point_ids": [self.point["id"]],
            "still_path": f"media/{asset_id}.png",
        }
        asset.update(overrides)
        path = self.root / asset["still_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(VALID_PNG if kind == "real_photo" else b"manual-live-photo-still")
        if kind == "live_photo":
            asset.setdefault("motion_path", f"media/{asset_id}.mov")
            motion = self.root / asset["motion_path"]
            motion.parent.mkdir(parents=True, exist_ok=True)
            motion.write_bytes(b"real-test-motion")
        return asset

    def decide(self, assets, **overrides):
        return decide_image(
            overrides.get("post", self.post),
            overrides.get("comment", self.comment),
            overrides.get("point", self.point),
            assets, self.config, self.root, overrides.get("used", set()),
        )

    def test_no_product_demonstration_means_no_image(self):
        asset = self.make_asset("real", "real_photo")
        result = self.decide([asset], point=None)
        self.assertFalse(result["image_recommended"])
        self.assertFalse(result["should_attach"])
        self.assertEqual(result["status"], "not_needed")
        self.assertIsNone(result["image_path"])

    def test_recommendation_without_real_asset_does_not_create_fallback_card(self):
        result = self.decide([])
        self.assertTrue(result["image_recommended"])
        self.assertFalse(result["should_attach"])
        self.assertEqual(result["status"], "missing_real_asset")
        self.assertIsNone(result["image_path"])

    def test_phone_live_photo_is_preferred_to_photo(self):
        photo = self.make_asset("photo", "real_photo")
        live = self.make_asset("live", "live_photo", still_path="media/live.heic")
        result = self.decide([photo, live])
        self.assertTrue(result["should_attach"])
        self.assertEqual(result["asset_id"], "live")
        self.assertEqual(result["asset_type"], "live_photo")
        self.assertEqual(result["publish_mode"], "manual_live_photo")
        self.assertEqual(result["motion_path"], "media/live.mov")

    def test_unauthorized_ai_or_missing_media_is_not_eligible(self):
        unauthorized = self.make_asset("unauthorized", "real_photo", authorization_verified=False)
        generated = self.make_asset("generated", "real_photo", ai_generated=True)
        missing = self.make_asset("missing", "real_photo")
        (self.root / missing["still_path"]).unlink()
        result = self.decide([unauthorized, generated, missing])
        self.assertEqual(result["status"], "missing_real_asset")

    def test_explicit_product_point_mismatch_is_not_eligible(self):
        photo = self.make_asset("photo", "real_photo", product_point_ids=["another-point"])
        result = self.decide([photo])
        self.assertEqual(result["status"], "missing_real_asset")

    def test_product_screenshot_type_is_rejected(self):
        screenshot = self.make_asset("screen", "real_photo")
        screenshot["type"] = "product_screenshot"
        result = self.decide([screenshot])
        self.assertEqual(result["status"], "missing_real_asset")

    def test_batch_does_not_reuse_asset_and_reacts_to_selected_variant(self):
        asset = self.make_asset("shared", "real_photo")
        drafts = [{
            "post_title": "帖子",
            "pain_point": "follow_reading",
            "pain_points": ["follow_reading"],
            "product_point": self.point,
            "selected_variant": 0,
            "variants": [{"text": "先听一句，不用强迫整页。"}, self.comment],
        }, {
            "post_title": "另一帖",
            "pain_point": "follow_reading",
            "pain_points": ["follow_reading"],
            "product_point": self.point,
            "selected_variant": 1,
            "variants": [{"text": "先听一句。"}, self.comment],
        }]
        refresh_draft_images(drafts, self.root, {**self.config, "assets": [asset]})
        self.assertEqual(drafts[0]["image_decision"]["status"], "not_needed")
        self.assertTrue(drafts[1]["image_decision"]["should_attach"])
        drafts[0]["selected_variant"] = 1
        drafts[1]["selected_variant"] = 0
        refresh_draft_images(drafts, self.root, {**self.config, "assets": [asset]})
        self.assertTrue(drafts[0]["image_decision"]["should_attach"])
        self.assertEqual(drafts[1]["image_decision"]["status"], "not_needed")

    def test_live_photo_cannot_be_silently_sent_as_static_image(self):
        live = self.make_asset("live", "live_photo", still_path="media/live.heic")
        decision = self.decide([live])
        draft = {
            "id": "d1",
            "status": "approved",
            "post_url": "https://example.invalid/post",
            "variants": [self.comment],
            "selected_variant": 0,
            "image_path": decision["image_path"],
            "image_decision": decision,
        }
        strategy = {"browser": {"selectors": {
            "comment_input": "#comment", "submit_button": "#submit", "image_input": "#image",
        }}}
        account = {"storage_state": "secrets/state.json"}
        with patch("send_adapter.ROOT", self.root):
            with self.assertRaisesRegex(RuntimeError, "不自动降级"):
                BrowserAdapter().process(
                    draft, account=account, strategy=strategy, confirm=True, with_image=True,
                )
            draft["image_decision"] = {**decision, "asset_type": "real_photo"}
            with self.assertRaisesRegex(RuntimeError, "JPG"):
                BrowserAdapter().process(
                    draft, account=account, strategy=strategy, confirm=True, with_image=True,
                )

    def test_manual_adapter_receives_automatic_image_decision(self):
        draft = {
            "id": "d1", "status": "approved", "image_path": "media/photo.jpg",
            "image_decision": {"should_attach": True, "asset_type": "real_photo"},
        }
        result = ManualAdapter().process(draft, account={}, with_image=True)
        self.assertTrue(result["with_image"])
        self.assertEqual(result["image_path"], "media/photo.jpg")
        self.assertFalse(result["external_posted"])

    def test_asset_library_validator_explains_invalid_tags_and_duplicate_ids(self):
        valid = self.make_asset("shared", "real_photo")
        duplicate = dict(valid, pain_points=["not-a-pain"], product_point_ids="wrong-type")
        result = validate_library(
            {"assets": [valid, duplicate]}, self.root,
            {"points": [{"id": self.point["id"]}]},
        )
        self.assertFalse(result["valid"])
        self.assertEqual(result["usable"], 0)
        self.assertEqual(result["invalid"], 2)
        self.assertIn("duplicate_id", result["assets"][0]["issues"])
        self.assertIn("unknown_pain_points:not-a-pain", result["assets"][1]["issues"])
        self.assertIn("product_point_ids_must_be_a_string_list", result["assets"][1]["issues"])

    def test_real_photo_rejects_fake_content_and_suffix_mismatch(self):
        fake = self.make_asset("fake", "real_photo")
        (self.root / fake["still_path"]).write_bytes(b"not-an-image")
        self.assertIn("invalid_or_unsupported_image_content", asset_issues(fake, self.root))
        mismatch = self.make_asset("mismatch", "real_photo", still_path="media/mismatch.jpg")
        self.assertIn("image_suffix_content_mismatch", asset_issues(mismatch, self.root))

    def test_upload_waits_for_completion_and_verifies_comment_text(self):
        events = []

        class FakeLocator:
            def __init__(self, name):
                self.name = name
                self.first = self

            def set_input_files(self, value):
                events.append(("set", self.name, value))

            def wait_for(self, **kwargs):
                events.append(("wait", self.name, kwargs["state"]))

            def is_visible(self):
                events.append(("visible", self.name))
                return True

        class FakePage:
            def locator(self, selector):
                return FakeLocator(selector)

        upload_static_image(
            FakePage(), self.root / "photo.png",
            {"image_input": "input", "image_uploaded": "uploaded"}, 5000,
        )
        self.assertEqual([event[:2] for event in events], [
            ("set", "input"), ("wait", "uploaded"), ("visible", "uploaded"),
        ])

        class InputLocator:
            def __init__(self, value):
                self.value = value

            def input_value(self):
                return self.value

        verify_filled_comment(InputLocator("完整评论"), "完整评论")
        with self.assertRaisesRegex(RuntimeError, "核对失败"):
            verify_filled_comment(InputLocator("不完整"), "完整评论")


if __name__ == "__main__":
    unittest.main()
