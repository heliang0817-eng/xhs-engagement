import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from discover import build_decision, detect_commercial, discover, discover_prepared, prefilter_posts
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

    def test_decision_pending_post_is_selected_by_rules(self):
        post = {
            "id": "d1", "title": "纠结中，要不要给娃入牛津树",
            "content": "一直犹豫要不要开始刷牛津树，选哪本入门比较好", "published_at": "2026-12-03",
            "published_at_source": "search_card",
        }
        selected, rejected = discover([post], self.config, set(), self.run_date)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["analysis_source"], "rules_decision")
        self.assertEqual(selected[0]["intent"], "reading_help")

    def test_mentioning_second_hand_alone_is_not_commercial(self):
        post = dict(self.post, title="牛津树不跟读怎么办", content="求助，孩子不开口，家里闲置一套1-2阶")
        selected, rejected = discover([post], self.config, set(), self.run_date)
        self.assertEqual(len(selected), 1, rejected)
        self.assertNotIn("excluded_commercial", [item["reason"] for item in rejected])

    def test_decision_post_with_weak_commercial_is_selected_and_flagged(self):
        post = {
            "id": "d2", "title": "纠结中",
            "content": "牛津树1-2阶出闲置还是留着？孩子不喜欢读，纠结中",
            "published_at": "2026-12-03", "published_at_source": "search_card",
        }
        selected, rejected = discover([post], self.config, set(), self.run_date)
        self.assertEqual(len(selected), 1, rejected)
        self.assertTrue(selected[0]["decision_weak_commercial"])
        self.assertEqual(selected[0]["intent"], "reading_help")

    def test_game_noise_post_is_rejected_even_if_ort_matches(self):
        post = {
            "id": "n1", "title": "打ORT其实是FGO期中考试",
            "content": "没五星也能打过ORT，AI自动打", "published_at": "2026-12-03",
            "published_at_source": "search_card",
        }
        selected, rejected = discover([post], self.config, set(), self.run_date)
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "not_oxford_reading_tree")
        self.assertIn("noise=", rejected[0]["detail"])

    def test_tutorial_and_ask_posts_are_selected_as_weak_interest(self):
        tutorial = {
            "id": "t1", "title": "牛津树六步读法（英渣家庭适用）",
            "content": "亲身示范4步读法，0基础也能轻松开口", "published_at": "2026-12-03",
            "published_at_source": "search_card",
        }
        ask = {
            "id": "t2", "title": "哪位姐妹可以出给我牛津树6到9呀",
            "content": "求音频资源，谢谢", "published_at": "2026-12-03",
            "published_at_source": "search_card",
        }
        selected, rejected = discover([tutorial, ask], self.config, set(), self.run_date)
        self.assertEqual(rejected, [])
        sources = [item["analysis_source"] for item in selected]
        self.assertIn("weak_interest", sources)
        self.assertIn("ask_resource", sources)
        self.assertTrue(all(item["intent"] == "reading_help" for item in selected))

    def test_unverifiable_publish_date_is_rejected_as_hard_rule(self):
        post = dict(self.post, published_at="2026-12-03", published_at_source="unknown")
        selected, rejected = discover([post], self.config, set(), self.run_date)
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "published_date_unverifiable")

    def test_stale_post_outside_30_day_window_is_rejected(self):
        post = dict(self.post, published_at="2026-10-01", days_ago=None, published_at_source="json_ld")
        selected, rejected = discover([post], self.config, set(), self.run_date)
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "outside_30_day_window")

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
        self.assertEqual(rejected[0]["reason"], "semantic_not_related")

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

    def test_idle_book_request_without_transaction_context_is_not_commercial(self):
        text = "谁家有闲置的牛三牛四，还是再想试下"
        hits, weak, context = detect_commercial(text, self.config)
        self.assertEqual(hits, [])
        self.assertEqual(weak, ["闲置"])
        self.assertEqual(context, [])
        post = dict(self.post, title="牛津树求助", content=text)
        semantic = self.semantic(
            post, evidence=["还是再想试下"],
            pain_points=["general"], primary_pain_point="general",
            field_evidence={
                "is_oxford_related": "牛津树", "intent": "还是再想试下",
                "status": "谁家有闲置的牛三牛四", "pain_points.general": "谁家有闲置的牛三牛四",
                "context_specificity": "谁家有闲置的牛三牛四", "reading_scene": "牛津树",
            },
        )
        self.assertFalse(semantic["needs_review"])
        selected, rejected = discover([post], self.config, set(), self.run_date, semantic_by_id={"p1": semantic})
        self.assertEqual([item["id"] for item in selected], ["p1"])
        self.assertEqual(rejected, [])
        self.assertIn("weak_commercial_signal:闲置", selected[0]["normalization_warnings"])

    def test_idle_book_request_with_transaction_context_is_commercial(self):
        text = "闲置转让，价格私聊，牛津树牛三牛四"
        hits, weak, context = detect_commercial(text, self.config)
        self.assertIn("闲置", hits)
        self.assertEqual(weak, ["闲置"])
        self.assertTrue(context)
        post = dict(self.post, title="牛津树转让", content=text)
        semantic = self.semantic(
            post, intent="commercial", evidence=["闲置转让"],
            pain_points=["general"], primary_pain_point="general",
            field_evidence={
                "is_oxford_related": "牛津树", "intent": "转让", "status": "闲置转让",
                "pain_points.general": "闲置转让", "context_specificity": "价格私聊",
                "reading_scene": "牛津树",
            },
        )
        self.assertFalse(semantic["needs_review"])
        selected, rejected = discover([post], self.config, set(), self.run_date, semantic_by_id={"p1": semantic})
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["reason"], "excluded_commercial")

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

    def test_semantic_failure_rule_rejection_reopens_next_day(self):
        post = dict(self.post, title="今天午饭真好吃", content="和阅读完全无关")
        prepared, _ = prefilter_posts([post], self.config, set(), self.run_date)
        metadata = {
            "mode": "openai", "model": "test-model",
            "errors": [{"id": "p1", "error": "TimeoutError: timed out"}],
        }
        selected, rejected = discover_prepared(
            prepared, self.config, semantic_metadata=metadata,
        )
        self.assertEqual(selected, [])
        self.assertEqual(rejected[0]["analysis_source"], "rules_after_semantic_error")
        decision = build_decision(rejected[0], self.run_date, config=self.config)
        self.assertEqual(decision["next_review_at"], "2026-12-05")
        self.assertEqual(decision["semantic_failure"]["model"], "test-model")
        _, same_day = prefilter_posts([post], self.config, set(), self.run_date, decisions={"p1": decision})
        self.assertEqual(same_day[0]["reason"], "deferred_until_review")
        next_day, _ = prefilter_posts([post], self.config, set(), date(2026, 12, 5), decisions={"p1": decision})
        self.assertEqual([item["id"] for item in next_day], ["p1"])

    def test_explicit_rule_mode_keeps_stable_rejection(self):
        post = dict(self.post, title="今天午饭真好吃", content="和阅读完全无关")
        prepared, _ = prefilter_posts([post], self.config, set(), self.run_date)
        _, rejected = discover_prepared(prepared, self.config, semantic_metadata={
            "mode": "off", "errors": [{"id": "p1", "error": "not_a_model_call"}],
        })
        self.assertNotIn("semantic_failure", rejected[0])
        decision = build_decision(rejected[0], self.run_date, config=self.config)
        self.assertIsNone(decision["next_review_at"])


if __name__ == "__main__":
    unittest.main()
