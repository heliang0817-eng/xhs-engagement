import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from discover import build_decision, discover, prefilter_posts
from lib.state import load_json
from run_daily import scoped_force_state
from semantic import resolve_semantic, validate_result


class ScreeningHardeningTest(unittest.TestCase):
    def setUp(self):
        self.config = load_json(ROOT / "config/keywords.json", {})
        self.run_date = date(2026, 12, 4)
        self.post = {
            "id": "p1", "title": "牛津树不跟读怎么办",
            "content": "孩子每天不开口，请问怎么办？", "days_ago": 1,
        }

    def semantic(self, post, **changes):
        value = {
            "is_oxford_related": True, "intent": "reading_help", "status": "open",
            "pain_points": ["follow_reading"], "primary_pain_point": "follow_reading",
            "child_age": None, "book_level": None,
            "context_specificity": "specific", "reading_scene": "parent_child_reading",
            "confidence": "high", "evidence": ["孩子每天不开口"],
            "field_evidence": {
                "is_oxford_related": "牛津树", "intent": "怎么办", "status": "不开口",
                "pain_points.follow_reading": "不跟读", "context_specificity": "每天不开口",
                "reading_scene": "牛津树",
            },
            "reason": "明确的阅读求助",
        }
        value.update(changes)
        return validate_result(value, post)

    def test_duplicate_ids_are_quarantined_before_semantic(self):
        posts = [dict(self.post), dict(self.post, content="不同正文")]
        prepared, rejected = prefilter_posts(posts, self.config, set(), self.run_date)
        self.assertEqual(prepared, [])
        self.assertEqual(len(rejected), 2)
        self.assertTrue(all(item["reason"] == "duplicate_id_batch" for item in rejected))
        self.assertTrue(all(item["disposition"] == "manual_review" for item in rejected))
        semantic, metadata = resolve_semantic(prepared, "file", "data/semantic_results.sample.json")
        self.assertEqual(semantic, {})
        self.assertEqual(metadata["semantic_count"], 0)

    def test_low_confidence_unrelated_post_does_not_enter_candidates(self):
        post = dict(self.post, title="今天午饭真好吃", content="和阅读完全无关")
        semantic = self.semantic(
            post, is_oxford_related=False, intent="uncertain", status="uncertain",
            confidence="low", evidence=[], field_evidence={},
            pain_points=["general"], primary_pain_point="general",
        )
        selected, rejected = discover([post], self.config, set(), self.run_date, semantic_by_id={"p1": semantic})
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "semantic_needs_review")

    def test_unsupported_age_evidence_is_removed_and_quarantined(self):
        semantic = self.semantic(self.post, child_age=5)
        self.assertIsNone(semantic["child_age"])
        self.assertTrue(semantic["needs_review"])
        self.assertIn("missing_field_evidence:child_age", semantic["review_flags"])

    def test_unrelated_age_quote_is_rejected_even_when_key_exists(self):
        fields = {
            "is_oxford_related": "牛津树", "intent": "怎么办", "status": "不开口",
            "child_age": "孩子每天不开口", "pain_points.follow_reading": "不跟读",
            "context_specificity": "每天不开口", "reading_scene": "牛津树",
        }
        semantic = self.semantic(self.post, child_age=5, field_evidence=fields)
        self.assertIsNone(semantic["child_age"])
        self.assertIn("field_evidence_mismatch:child_age", semantic["review_flags"])
        self.assertTrue(semantic["needs_review"])

    def test_commercial_keyword_semantic_help_conflict_is_not_auto_rejected(self):
        post = dict(self.post, content="这套不是团购，自己买的。孩子每天不开口，请问怎么办？")
        semantic = self.semantic(post)
        self.assertFalse(semantic["needs_review"])
        selected, rejected = discover([post], self.config, set(), self.run_date, semantic_by_id={"p1": semantic})
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "rule_semantic_conflict")
        self.assertEqual(rejected[0]["disposition"], "manual_review")

    def test_primary_general_conflict_is_quarantined(self):
        field_evidence = {
            "is_oxford_related": "牛津树", "intent": "怎么办", "status": "不开口",
            "pain_points.persistence": "不跟读", "context_specificity": "每天不开口",
            "reading_scene": "牛津树",
        }
        semantic = self.semantic(
            self.post, pain_points=["general", "persistence"], primary_pain_point="general",
            field_evidence=field_evidence,
        )
        self.assertTrue(semantic["needs_review"])
        self.assertIn("semantic_general_pain_conflict", semantic["review_flags"])

    def test_cross_author_exact_duplicate_is_deterministic(self):
        posts = [dict(self.post, id="b"), dict(self.post, id="a")]
        selected, rejected = discover(posts, self.config, set(), self.run_date)
        self.assertEqual([item["id"] for item in selected], ["a"])
        self.assertEqual(rejected[0]["reason"], "duplicate_content_batch")
        self.assertEqual(rejected[0]["detail"], "duplicate_of=a")

    def test_short_date_and_invalid_record_are_safe_before_semantic(self):
        short = dict(self.post, id="short", days_ago=None, published_at="12-01")
        prepared, rejected = prefilter_posts([None, short], self.config, set(), self.run_date)
        self.assertEqual([item["id"] for item in prepared], ["short"])
        self.assertEqual(prepared[0]["published_at"], "2026-12-01")
        self.assertEqual(rejected[0]["reason"], "invalid_record")
        resolve_semantic(prepared, "file", "data/semantic_results.sample.json")

    def test_rejected_post_reopens_when_config_version_changes(self):
        post = dict(self.post, title="牛津树日常记录", content="只是分享日常。")
        first, rejected = discover([post], self.config, set(), self.run_date)
        self.assertEqual(first, [])
        decision = build_decision(rejected[0], self.run_date, config=self.config)
        _, same = discover([post], self.config, set(), self.run_date, decisions={"p1": decision})
        self.assertEqual(same[0]["reason"], "already_decided")
        updated = dict(self.config, version=self.config["version"] + 1)
        _, reopened = discover([post], updated, set(), self.run_date, decisions={"p1": decision})
        self.assertNotEqual(reopened[0]["reason"], "already_decided")

    def test_edited_selected_post_can_reprocess_despite_seen_id(self):
        selected, _ = discover([self.post], self.config, set(), self.run_date)
        decision = build_decision(selected[0], self.run_date, selected=True, config=self.config)
        edited = dict(self.post, content="编辑后：孩子每天不开口，而且开始抗拒，请问怎么办？")
        reprocessed, _ = discover([edited], self.config, {"p1"}, self.run_date, decisions={"p1": decision})
        self.assertEqual([item["id"] for item in reprocessed], ["p1"])

    def test_force_replays_only_requested_date(self):
        seen = {"today", "old"}
        decisions = {
            "today": {"decided_at": "2026-12-04", "decision": "selected"},
            "old": {"decided_at": "2026-12-03", "decision": "selected"},
        }
        run_seen, run_decisions, force_ids = scoped_force_state(seen, decisions, "2026-12-04", True)
        self.assertEqual(run_seen, {"old"})
        self.assertEqual(set(run_decisions), {"old"})
        self.assertEqual(force_ids, {"today"})
        self.assertEqual(decisions["old"]["decision"], "selected")

    def test_out_of_target_age_caps_priority_at_c(self):
        post = dict(self.post, content="12 岁孩子每天不开口，请问怎么办？", comment_count=0, marketing_comment_count=0)
        selected, _ = discover([post], self.config, set(), self.run_date)
        self.assertEqual(selected[0]["priority_band"], "C")
        self.assertIn("outside_target_age", selected[0]["fit_flags"])


if __name__ == "__main__":
    unittest.main()
