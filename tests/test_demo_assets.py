import base64
import json
import sys
import threading
import unittest
import urllib.request
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "ui"))

from automation import auto_eligibility_issues
from image_decision import asset_is_usable, attach_demo_images, decide_image, load_demo_asset_library
from send_comments import blocked_by_demo_image
from serve import Handler, UI_ROOT, demo_payload

# 演示截图（App Store 官方图）因版权与体积不入库；缺失时用最小占位图补齐供逻辑验证
DEMO_PLACEHOLDER_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


class DemoAssetTest(unittest.TestCase):
    def setUp(self):
        config = json.loads((ROOT / "config/image_assets.demo.json").read_text(encoding="utf-8"))
        self.generated = []
        for asset in config["assets"]:
            target = ROOT / asset.get("still_path", "")
            if not target.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(DEMO_PLACEHOLDER_PNG)
                self.generated.append(target)

    def tearDown(self):
        for target in self.generated:
            target.unlink(missing_ok=True)

    def test_demo_assets_are_loaded_but_never_publishable(self):
        config = load_demo_asset_library(ROOT)
        self.assertEqual(config["purpose"], "local_ui_demo_only")
        self.assertFalse(config["publishable"])
        self.assertEqual(len(config["assets"]), 5)
        for asset in config["assets"]:
            self.assertFalse(asset["publishable"])
            self.assertTrue(asset["demo_only"])
            self.assertFalse(asset_is_usable(asset, ROOT))

    def test_demo_assets_are_excluded_from_real_image_selection(self):
        config = load_demo_asset_library(ROOT)
        config["visual_product_points"] = ["reading-motivation-system"]
        post = {"pain_point": "persistence", "pain_points": ["persistence"]}
        point = {"id": "reading-motivation-system"}
        comment = {"text": "可以了解下奇奇学 TappReading 的阅读奖励"}
        result = decide_image(post, comment, point, config["assets"], config, ROOT)
        self.assertEqual(result["status"], "missing_real_asset")
        self.assertFalse(result["should_attach"])
        self.assertIsNone(result["asset_id"])

    def test_demo_images_attach_to_ui_drafts_but_block_sending(self):
        config = load_demo_asset_library(ROOT)
        drafts = [{
            "id": "d1", "pain_point": "persistence",
            "product_point": {"id": "reading-motivation-system"},
        }]
        attach_demo_images(drafts, config, ROOT)
        decision = drafts[0]["demo_image_decision"]
        self.assertEqual(decision["status"], "demo_only")
        self.assertFalse(decision["publishable"])
        self.assertNotIn("image_decision", drafts[0])
        self.assertNotIn("image_path", drafts[0])
        self.assertEqual(blocked_by_demo_image(drafts[0]), "demo_image_not_publishable")
        self.assertIn(
            "demo_image_not_publishable",
            auto_eligibility_issues(drafts[0], {"input_source": "human_import"}, {
                "allowed_input_sources": ["human_import"],
                "allowed_content_sources": ["human_edited"],
                "allowed_post_hosts": ["www.xiaohongshu.com"],
            }),
        )

    def test_ui_demo_payload_contains_demo_image_decisions(self):
        payload = demo_payload()
        attached = [item for item in payload["drafts"] if item.get("demo_image_decision")]
        self.assertTrue(attached)
        self.assertTrue(all(item["demo_image_decision"]["publishable"] is False for item in attached))
        self.assertTrue(all(item.get("image_path") is None for item in attached))

    def test_ui_serves_demo_assets_without_allowing_writes(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(UI_ROOT)))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with urllib.request.urlopen(base + "/api/demo-assets", timeout=5) as response:
                config = json.loads(response.read().decode("utf-8"))
            self.assertEqual(len(config["assets"]), 5)
            self.assertTrue(all(asset["still_url"].startswith("/assets/demo/") for asset in config["assets"]))
            with urllib.request.urlopen(base + config["assets"][0]["still_url"], timeout=5) as response:
                self.assertEqual(response.headers["Content-Type"], "image/jpeg")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
