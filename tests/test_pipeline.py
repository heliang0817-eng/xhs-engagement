import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from discover import build_decision, discover, prune_history
from draft import check_comment, make_drafts, make_variants
from evaluate_screening import evaluate
from lib.state import load_json, save_json
from review_queue import (
    approve_draft, edit_draft, reject_draft, render_queue, select_variant,
)
from review_queue import main as review_queue_main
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
        self.assertEqual(len(selected), 7)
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

    def test_generic_template_requires_human_edit_then_can_be_approved(self):
        post = next(item for item in load_json(ROOT / "data/sample_posts.json", []) if item["id"] == "demo-014")
        selected, _ = discover([post], self.keywords, set(), self.run_date)
        product = {"product_name": "奇奇学 TappReading", "points": []}
        content = load_json(ROOT / "config/content_strategy.json", {})
        with tempfile.TemporaryDirectory() as temp:
            draft = make_drafts({"selected": selected}, self.strategy, product, temp, "2026-12-04", content)[0]
        data = {"drafts": [draft]}
        self.assertIsNone(draft["product_point"])
        with self.assertRaisesRegex(ValueError, "未通过校验"):
            edit_draft(data, draft["id"], "每页不开口可以用奇奇学 TappReading 的 AI 精准纠音，保证孩子马上愿意读。", ["每页都不开口"])
        edited = edit_draft(
            data, draft["id"],
            "每页都不开口时，可以先把目标缩成一句，愿意听就先听熟；也可以顺带了解下奇奇学 TappReading 的阅读方式，再决定是否适合。",
            ["每页都不开口"],
        )
        self.assertEqual(edited["status"], "pending_review")
        self.assertEqual(edited["content_generation"]["source"], "human_edited")
        self.assertEqual(approve_draft(data, draft["id"], self.strategy, content)["status"], "approved")
        self.assertFalse(draft["risk_checks"]["product_point_verified"])

    def test_drafts_have_three_safe_variants_and_no_external_post(self):
        selected, rejected = discover(self.posts, self.keywords, set(), self.run_date)
        with tempfile.TemporaryDirectory() as temp:
            drafts = make_drafts({"selected": selected}, self.strategy, self.product, temp, "2026-12-04")
            self.assertEqual(list(Path(temp).rglob("*.svg")), [])
        self.assertEqual(len(drafts), 7)
        self.assertTrue(all(len(item["variants"]) == 3 for item in drafts))
        self.assertTrue(all(item["status"] == "needs_copy_edit" for item in drafts))
        self.assertTrue(all(variant["used_evidence"] for item in drafts for variant in item["variants"]))
        self.assertTrue(all("template_requires_human_copy_edit" in item["risk_checks"]["copy_edit_flags"] for item in drafts))
        self.assertTrue(all(not item["external_posted"] for item in drafts))
        self.assertTrue(all(item["image_path"] is None for item in drafts))
        self.assertTrue(all(item["image_decision"]["status"] == "missing_real_asset" for item in drafts))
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
        selected, rejected = discover(posts, self.keywords, set(), self.run_date, limit=8)
        self.assertEqual(len(selected), 8)
        self.assertEqual(selected[0]["id"], "demo-014")
        self.assertEqual(selected[0]["priority_score"], 90)
        self.assertEqual(selected[0]["child_age"], 5)
        self.assertEqual(selected[0]["book_level"], 2)
        self.assertIn("daily_review_limit", {item["reason"] for item in rejected})
        multi = next(item for item in selected if item["id"] == "demo-015")
        self.assertEqual(multi["pain_points"], ["follow_reading", "persistence"])

    def test_relative_date_with_clock_time_is_parseable(self):
        from discover import parse_published_at

        for text, expected_days in [("昨天 13:24", 1), ("今天 09:05", 0), ("3天前 20:10", 3)]:
            parsed = parse_published_at(text, self.run_date, "Asia/Shanghai")
            self.assertEqual((self.run_date - parsed).days, expected_days)

    def test_intent_bucket_orders_help_posts_before_weak_interest(self):
        from semantic import validate_result

        base = {"title": "牛津树不跟读怎么办", "content": "求助，孩子不开口", "days_ago": 2,
                "published_at": "2026-12-02", "published_at_source": "search_card"}
        help_post = dict(base, id="help-post", title="牛津树不跟读怎么办", content="求助，孩子不开口")
        backup_post = dict(base, id="backup-post", title="牛津树六步读法",
                           content="亲身示范四步读法，零基础也能开口")
        posts = [backup_post, help_post]
        semantics = {}
        for post in posts:
            raw = {
                "is_oxford_related": True,
                "intent": "reading_help" if post["id"] == "help-post" else "uncertain",
                "status": "open" if post["id"] == "help-post" else "uncertain",
                "confidence": "medium",
                "context_specificity": "generic",
                "reading_scene": "graded_reading",
                "pain_points": ["general"],
                "primary_pain_point": "general",
                "child_age": None,
                "book_level": None,
                "evidence": [post["content"]],
                "field_evidence": {},
            }
            semantics[post["id"]] = validate_result(raw, post)
        selected, _ = discover(posts, self.keywords, set(), self.run_date, semantic_by_id=semantics)
        self.assertEqual([item["id"] for item in selected], ["help-post", "backup-post"])
        self.assertEqual(selected[0]["intent_class"], "target")
        self.assertEqual(selected[1]["intent_class"], "backup")

    def test_reopened_question_is_not_excluded_as_resolved(self):
        posts = load_json(ROOT / "data/sample_posts.json", [])
        selected, rejected = discover(posts, self.keywords, set(), self.run_date)
        self.assertIn("demo-017", {item["id"] for item in selected})
        self.assertNotIn("demo-017", {item["id"] for item in rejected if item["reason"] == "excluded_resolved"})

    def test_daily_limit_is_applied_once(self):
        selected, rejected = discover(self.posts, self.keywords, set(), self.run_date, limit=3)
        self.assertEqual(len(selected), 3)
        self.assertEqual(sum(item["reason"] == "daily_review_limit" for item in rejected), 4)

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

    def test_template_uses_explicit_primary_pain_point(self):
        selected, _ = discover(self.posts, self.keywords, set(), self.run_date)
        post = dict(selected[0], pain_point="pronunciation", pain_points=["general", "pronunciation"])
        variants = make_variants(post, self.product, load_json(ROOT / "config/content_strategy.json", {}))
        self.assertIn("发音这块先别急着每个音都纠", variants[0]["text"])
        self.assertNotIn("先从能坚持的小目标开始，会轻松一点。", variants[0]["text"])

    def test_template_requires_valid_human_edit_before_approval(self):
        selected, _ = discover(self.posts, self.keywords, set(), self.run_date)
        draft = make_drafts({"selected": selected[:1]}, self.strategy, self.product, "unused", "2026-12-04")[0]
        data = {"drafts": [draft]}
        self.assertEqual(draft["status"], "needs_copy_edit")
        with self.assertRaisesRegex(ValueError, "只有 pending_review"):
            approve_draft(data, draft["id"])
        original = draft["variants"][0]["text"]
        with self.assertRaisesRegex(ValueError, "未通过校验"):
            edit_draft(data, draft["id"], "保过，TappReading", [draft["post_title"]])
        self.assertEqual(draft["variants"][0]["text"], original)
        detail = draft["post_content"][:6]
        self.assertIn(detail, draft["post_content"])
        edited = f"{detail}，先把目标缩成一小段，愿意听就先听熟；再把奇奇学的 TappReading 当作一个了解项，合不合适再决定。"
        edit_draft(data, draft["id"], edited, [detail], "人工口语化改写")
        self.assertEqual(draft["status"], "pending_review")
        self.assertEqual(draft["content_generation"]["source"], "human_edited")
        approve_draft(data, draft["id"])
        self.assertEqual(draft["status"], "approved")
        self.assertEqual([item["action"] for item in draft["review_history"]], ["edit_comment", "approve"])

    def test_legacy_draft_without_post_content_cannot_be_approved(self):
        selected, _ = discover(self.posts, self.keywords, set(), self.run_date)
        draft = make_drafts({"selected": selected[:1]}, self.strategy, self.product, "unused", "2026-12-04")[0]
        draft.pop("post_content", None)
        draft["status"] = "pending_review"
        data = {"drafts": [draft]}
        content_config = load_json(ROOT / "config/content_strategy.json", {})
        with self.assertRaisesRegex(ValueError, "缺少原帖正文"):
            approve_draft(data, draft["id"], self.strategy, content_config)

    def test_generated_draft_variant_selection_rejection_and_source_label(self):
        selected, _ = discover(self.posts, self.keywords, set(), self.run_date)
        fixtures = load_json(ROOT / "data/comment_results.sample.json", {})
        post = next(item for item in selected if item["id"] in fixtures)
        generated = fixtures[post["id"]]
        draft = make_drafts(
            {"selected": [post]}, self.strategy, self.product, "unused", "2026-12-04",
            load_json(ROOT / "config/content_strategy.json", {}), {post["id"]: generated},
        )[0]
        data = {"input_source": "imported", "drafts": [draft]}
        draft["post_url"] = "https://www.xiaohongshu.com/explore/real123"
        select_variant(data, draft["id"], 2, "人工选择拆解版")
        self.assertEqual(draft["selected_variant"], 1)
        self.assertIn("真实采集或人工导入链接", render_queue(data))
        self.assertNotIn("演示样例", render_queue(data))
        reject_draft(data, draft["id"], "语境不适合产品建议")
        self.assertEqual(draft["status"], "rejected")
        self.assertEqual(draft["review_history"][-1]["reason"], "语境不适合产品建议")
        with self.assertRaisesRegex(ValueError, "只有 pending_review"):
            approve_draft(data, draft["id"])
        with self.assertRaisesRegex(ValueError, "已批准或已发送草稿不可修改"):
            select_variant(data, draft["id"], 1)

    def test_unvalidated_generated_similar_variants_are_blocked(self):
        selected, _ = discover(self.posts, self.keywords, set(), self.run_date)
        fixtures = load_json(ROOT / "data/comment_results.sample.json", {})
        post = next(item for item in selected if item["id"] in fixtures)
        fixture = fixtures[post["id"]]
        first = fixture["variants"][0]
        similar = {
            "provider": "test", "model": "test", "variants": [
                {"style": style, "text": first["text"], "used_evidence": first["used_evidence"]}
                for style in ("resonance", "breakdown", "light_suggestion")
            ],
        }
        draft = make_drafts(
            {"selected": [post]}, self.strategy, self.product, "unused", "2026-12-04",
            load_json(ROOT / "config/content_strategy.json", {}), {post["id"]: similar},
        )[0]
        self.assertEqual(draft["status"], "blocked")
        self.assertTrue(any(flag.startswith("variant_similarity:") for flag in draft["risk_checks"]["naturalness_flags"]))

    def test_review_cli_can_select_variant_and_approve_atomically(self):
        selected, _ = discover(self.posts, self.keywords, set(), self.run_date)
        fixtures = load_json(ROOT / "data/comment_results.sample.json", {})
        post = next(item for item in selected if item["id"] in fixtures)
        content_config = load_json(ROOT / "config/content_strategy.json", {})
        draft = make_drafts(
            {"selected": [post]}, self.strategy, self.product, "unused", "2026-12-04",
            content_config, {post["id"]: fixtures[post["id"]]},
        )[0]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            save_json(root / "config/strategy.json", self.strategy)
            save_json(root / "config/content_strategy.json", content_config)
            save_json(root / "out/drafts.json", {"input_source": "sample", "drafts": [draft]})
            argv = [
                "review_queue.py", "--input", "out/drafts.json", "--output", "out/review.md",
                "--draft-id", draft["id"], "--select-variant", "2", "--approve",
            ]
            with patch("review_queue.ROOT", root), patch.object(sys, "argv", argv):
                review_queue_main()
            saved = load_json(root / "out/drafts.json", {})["drafts"][0]
            self.assertTrue((root / "out/review.md").is_file())
        self.assertEqual(saved["status"], "approved")
        self.assertEqual(saved["selected_variant"], 1)
        self.assertEqual([item["action"] for item in saved["review_history"]], ["select_variant", "approve"])


if __name__ == "__main__":
    unittest.main()
