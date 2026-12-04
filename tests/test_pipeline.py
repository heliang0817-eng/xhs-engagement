import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from discover import discover
from draft import check_comment, make_drafts
from lib.state import load_json, save_json
from send_adapter import BrowserAdapter, DryRunAdapter, ManualAdapter


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.posts = load_json(ROOT / "data/sample_posts.json", [])[:12]
        self.keywords = load_json(ROOT / "config/keywords.json", {})
        self.strategy = load_json(ROOT / "config/strategy.json", {})
        self.product = load_json(ROOT / "config/product_points.json", {})
        self.run_date = date(2026, 12, 4)

    def test_sample_filtering(self):
        selected, rejected = discover(self.posts, self.keywords, set(), self.run_date)
        self.assertEqual(len(selected), 6)
        reasons = {item["id"]: item["reason"] for item in rejected}
        self.assertEqual(reasons["demo-004"], "outside_30_day_window")
        self.assertEqual(reasons["demo-005"], "excluded_resolved")
        self.assertEqual(reasons["demo-006"], "excluded_commercial")
        self.assertEqual(reasons["demo-008"], "not_oxford_reading_tree")

    def test_seen_posts_are_idempotent(self):
        selected, _ = discover(self.posts, self.keywords, set(), self.run_date)
        seen = {item["id"] for item in selected}
        second, _ = discover(self.posts, self.keywords, seen, self.run_date)
        self.assertEqual(second, [])

    def test_drafts_have_three_safe_variants_and_no_external_post(self):
        selected, rejected = discover(self.posts, self.keywords, set(), self.run_date)
        with tempfile.TemporaryDirectory() as temp:
            drafts = make_drafts({"selected": selected}, self.strategy, self.product, temp, "2026-12-04")
        self.assertEqual(len(drafts), 6)
        self.assertTrue(all(len(item["variants"]) == 3 for item in drafts))
        self.assertTrue(all(item["status"] == "pending_review" for item in drafts))
        self.assertTrue(all(not item["external_posted"] for item in drafts))
        self.assertTrue(all("示例卖点" not in variant["text"] for item in drafts for variant in item["variants"]))

    def test_banned_and_fabricated_claims_are_blocked(self):
        self.assertIn("亲测有效", check_comment("亲测有效", self.strategy))
        self.assertIn("我家孩子", check_comment("我家孩子用了", self.strategy))

    def test_adapters_never_auto_post(self):
        draft = {"id": "d1", "status": "pending_review"}
        self.assertFalse(DryRunAdapter().process(draft)["external_posted"])
        self.assertEqual(ManualAdapter().process(draft)["status"], "skipped_not_approved")
        with self.assertRaises(NotImplementedError):
            BrowserAdapter().process(draft)

    def test_atomic_state_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "nested/state.json"
            save_json(path, {"ok": True})
            self.assertEqual(load_json(path, {}), {"ok": True})

    def test_priority_audience_and_new_limit(self):
        posts = load_json(ROOT / "data/sample_posts.json", [])
        selected, rejected = discover(posts, self.keywords, set(), self.run_date)
        self.assertEqual(len(selected), 8)
        self.assertEqual(selected[0]["id"], "demo-014")
        self.assertEqual(selected[0]["priority_score"], 95)
        self.assertEqual(selected[0]["child_age"], 5)
        self.assertEqual(selected[0]["book_level"], 2)
        self.assertIn("daily_review_limit", {item["reason"] for item in rejected})
        multi = next(item for item in selected if item["id"] == "demo-015")
        self.assertEqual(multi["pain_points"], ["follow_reading", "persistence"])

    def test_reopened_question_is_not_excluded_as_resolved(self):
        posts = load_json(ROOT / "data/sample_posts.json", [])
        selected, rejected = discover(posts, self.keywords, set(), self.run_date)
        self.assertIn("demo-017", {item["id"] for item in selected})
        self.assertNotIn("demo-017", {item["id"] for item in rejected if item["reason"] == "excluded_resolved"})

    def test_daily_limit_is_applied_once(self):
        selected, rejected = discover(self.posts, self.keywords, set(), self.run_date, limit=3)
        self.assertEqual(len(selected), 3)
        self.assertEqual(sum(item["reason"] == "daily_review_limit" for item in rejected), 3)

    def test_same_author_similar_history_is_rejected(self):
        raw = {"id": "new", "title": "牛津树不跟读怎么办啊", "content": "求助，还是不开口", "days_ago": 1, "author": "same"}
        history = [{"id": "old", "title": "牛津树不跟读怎么办", "author": "same"}]
        selected, rejected = discover([raw], self.keywords, set(), self.run_date, history)
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "duplicate_author_content")


if __name__ == "__main__":
    unittest.main()
