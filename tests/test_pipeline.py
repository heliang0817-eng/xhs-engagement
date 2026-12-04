import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from discover import build_decision, discover, prune_history
from draft import check_comment, make_drafts
from evaluate_screening import evaluate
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
        self.assertEqual(selected[0]["priority_score"], 90)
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
        raw = {"id": "new", "title": "牛津树不跟读怎么办啊", "content": "求助，还是不开口", "days_ago": 1, "author_id": "stable-a"}
        history = [{"id": "old", "title": "牛津树不跟读怎么办", "text": "牛津树不跟读怎么办求助，还是不开口", "author_id": "stable-a"}]
        selected, rejected = discover([raw], self.keywords, set(), self.run_date, history)
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "duplicate_author_content")

    def test_missing_authors_are_not_merged(self):
        posts = [
            {"id": "u1", "title": "牛津树不跟读怎么办", "content": "求助，孩子不开口？", "published_at": "2026-12-03"},
            {"id": "u2", "title": "牛津树发音不准怎么办", "content": "请问怎么纠音？", "published_at": "2026-12-03"},
        ]
        selected, rejected = discover(posts, self.keywords, set(), self.run_date)
        self.assertEqual({item["id"] for item in selected}, {"u1", "u2"})
        self.assertNotIn("same_author_batch", {item["reason"] for item in rejected})

    def test_ort_requires_ascii_word_boundary(self):
        false_positive = {"id": "ort", "title": "This is important: 求助怎么办？", "content": "不跟读，请问怎么办？", "days_ago": 1}
        selected, rejected = discover([false_positive], self.keywords, set(), self.run_date)
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "not_oxford_reading_tree")
        true_positive = dict(false_positive, id="ort-ok", title="ORT 不跟读怎么办")
        selected, _ = discover([true_positive], self.keywords, set(), self.run_date)
        self.assertEqual(selected[0]["id"], "ort-ok")

    def test_resolved_post_with_unrelated_you_is_still_excluded(self):
        post = {"id": "resolved", "title": "牛津树不跟读怎么办", "content": "已解决，谢谢大家，又买了一套。", "days_ago": 1}
        selected, rejected = discover([post], self.keywords, set(), self.run_date)
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "excluded_resolved")

    def test_retryable_decision_waits_until_next_day(self):
        post = {"id": "later", "title": "牛津树不跟读怎么办", "content": "求助，不开口", "days_ago": 1}
        decision = build_decision({"id": "later", "reason": "daily_review_limit"}, self.run_date)
        selected, rejected = discover([post], self.keywords, set(), self.run_date, decisions={"later": decision})
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "deferred_until_review")
        next_day = date(2026, 12, 5)
        selected, _ = discover([post], self.keywords, set(), next_day, decisions={"later": decision})
        self.assertEqual(selected[0]["id"], "later")

    def test_age_does_not_double_count_in_clarity(self):
        base = {"title": "牛津树不跟读怎么办", "content": "求助，每页都不开口", "days_ago": 1, "comment_count": 1, "marketing_comment_count": 0}
        without_age, _ = discover([dict(base, id="no-age")], self.keywords, set(), self.run_date)
        with_age, _ = discover([dict(base, id="age", content="5 岁，求助，每页都不开口")], self.keywords, set(), self.run_date)
        first, second = without_age[0], with_age[0]
        self.assertEqual(first["score_breakdown"]["clarity"], second["score_breakdown"]["clarity"])
        self.assertEqual(second["score_breakdown"]["fit"]["score"] - first["score_breakdown"]["fit"]["score"], 5)
        self.assertNotIn("zero_based", second)

    def test_input_normalization_and_score_reconciliation(self):
        post = {"id": "iso", "title": "牛津树不跟读怎么办", "content": "求助，不开口", "published_at": "2026-12-04T01:00:00+08:00", "comment_count": "1.2万", "marketing_comment_count": "bad"}
        selected, _ = discover([post], self.keywords, set(), self.run_date)
        item = selected[0]
        self.assertEqual(item["published_at"], "2026-12-04")
        self.assertEqual(item["comment_count"], 12000)
        self.assertIsNone(item["marketing_comment_count"])
        self.assertIn("invalid_marketing_comment_count", item["normalization_warnings"])
        self.assertEqual(item["priority_score"], sum(x["score"] for x in item["score_breakdown"].values()))

    def test_relative_date_and_deterministic_tie_break(self):
        base = {"title": "牛津树不跟读怎么办", "content": "求助，不开口", "published_at": "昨天"}
        first, _ = discover([dict(base, id="b", content="求助，不开口，内容B"), dict(base, id="a", content="求助，不开口，内容A")], self.keywords, set(), self.run_date)
        second, _ = discover([dict(base, id="a", content="求助，不开口，内容A"), dict(base, id="b", content="求助，不开口，内容B")], self.keywords, set(), self.run_date)
        self.assertEqual([x["id"] for x in first], [x["id"] for x in second])
        self.assertTrue(all(x["published_at"] == "2026-12-03" for x in first))

    def test_history_expires_and_example_evaluation_is_computable(self):
        old = [{"id": "old", "first_seen": "2026-01-01"}]
        self.assertEqual(prune_history(old, self.run_date, self.keywords), [])
        labels = load_json(ROOT / "data/screening_labels.example.json", {})
        result = evaluate(load_json(ROOT / "data/sample_posts.json", []), labels, self.keywords, self.run_date)
        self.assertEqual(result["precision"], 1.0)
        self.assertEqual(result["recall"], 1.0)


if __name__ == "__main__":
    unittest.main()
