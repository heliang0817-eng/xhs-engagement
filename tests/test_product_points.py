import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from draft import verified_point
from lib.config import load_product_config
from lib.state import load_json, save_json


class ProductPointTest(unittest.TestCase):
    def setUp(self):
        self.config = load_json(ROOT / "config/product_points.json", {})
        self.points = self.config["points"]

    def test_eight_source_checked_points_are_enabled_after_routing(self):
        self.assertEqual(len(self.points), 8)
        self.assertEqual(len({point["id"] for point in self.points}), 8)
        self.assertIs(self.config["generation_policy"]["pain_point_routing_enabled"], True)
        for point in self.points:
            self.assertIs(point["verified"], True)
            self.assertIs(point["enabled_for_generation"], True)
            self.assertTrue(point["evidence"].startswith("https://"))
            self.assertIn(point["source_type"], {
                "official_and_reviews", "official_only", "reviews_only",
            })

    def test_each_point_has_routing_and_claim_boundaries(self):
        for point in self.points:
            self.assertTrue(point["target_situations"], point["id"])
            self.assertTrue(point["pain_points"], point["id"])
            self.assertTrue(point["allowed_claims"], point["id"])
            self.assertTrue(point["forbidden_claims"], point["id"])
            self.assertTrue(
                point["official_claims"] or point["review_signals"]["examples"],
                point["id"],
            )

    def test_review_only_claim_keeps_review_attribution(self):
        point = next(item for item in self.points if item["source_type"] == "reviews_only")
        self.assertIn("App Store 评价", point["text"])
        self.assertFalse(point["official_claims"])
        self.assertGreater(point["review_signals"]["mention_count"], 1)

    def test_local_product_config_overrides_base_and_rejects_invalid_shape(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            save_json(root / "config/product_points.json", {"product_name": "基础产品", "points": [1]})
            local = root / "config/product_points.local.json"
            save_json(local, {"product_name": "本地产品"})
            self.assertEqual(load_product_config(root), {"product_name": "本地产品", "points": [1]})
            local.write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_product_config(root)

    def test_generation_requires_explicit_opt_in(self):
        self.assertEqual(verified_point(self.config), self.points[0]["text"])
        disabled = {"points": [dict(self.points[0], enabled_for_generation=False)]}
        self.assertEqual(verified_point(disabled), "")
        enabled = {"points": [dict(self.points[0], enabled_for_generation=True)]}
        self.assertEqual(verified_point(enabled), self.points[0]["text"])


if __name__ == "__main__":
    unittest.main()
