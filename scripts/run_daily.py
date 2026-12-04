import argparse
import json
from datetime import date, datetime
from pathlib import Path

from discover import (
    NO_NEW_DECISION_REASONS, build_decision, discover_prepared, prefilter_posts,
    prune_history, split_review_items,
)
from comment_generator import resolve_comments
from draft import make_drafts
from lib.state import append_jsonl, load_json, save_json
from report import render_report
from review_queue import render_queue
from send_adapter import get_adapter
from semantic import resolve_semantic

ROOT = Path(__file__).resolve().parents[1]


def scoped_force_state(seen, decisions, run_date, force=False):
    """Only the requested date is replayable; all other dates keep their state."""
    force_ids = {
        post_id for post_id, decision in decisions.items()
        if decision.get("decided_at") == run_date
    } if force else set()
    return seen - force_ids, {key: value for key, value in decisions.items() if key not in force_ids}, force_ids


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--input")
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--mode", default="dry_run", choices=["dry_run", "manual", "browser"])
    parser.add_argument("--force", action="store_true", help="显式重跑已有日期；默认同一天只生成一个批次")
    parser.add_argument("--semantic-mode", default="auto", choices=["off", "auto", "openai", "file"])
    parser.add_argument("--semantic-file", default="data/semantic_results.sample.json", help="明确标注的合成语义 fixture，不是真实模型结果")
    parser.add_argument("--content-mode", default="auto", choices=["off", "auto", "openai", "file"])
    parser.add_argument("--content-file", default="data/comment_results.sample.json", help="明确标注的合成评论 fixture，不是真实模型结果")
    args = parser.parse_args()
    if not args.sample and not args.input:
        parser.error("提供 --sample 或 --input；本工具不会伪造实时检索")
    run_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    input_path = "data/sample_posts.json" if args.sample else args.input
    run_dates_path = ROOT / "state/run_dates.json"
    run_dates = load_json(run_dates_path, [])
    if args.date in run_dates and not args.force:
        print(json.dumps({"date": args.date, "already_ran": True, "new_candidates": 0, "external_posted": 0}, ensure_ascii=False))
        return
    keywords = load_json(ROOT / "config/keywords.json", {})
    strategy = load_json(ROOT / "config/strategy.json", {})
    product_config = load_json(ROOT / "config/product_points.json", {})
    content_config = load_json(ROOT / "config/content_strategy.json", {})
    seen_path = ROOT / "state/seen_posts.json"
    history_path = ROOT / "state/post_history.json"
    decisions_path = ROOT / "state/post_decisions.json"
    seen = set(load_json(seen_path, []))
    decisions = load_json(decisions_path, {})
    seen_for_run, decisions_for_run, force_ids = scoped_force_state(seen, decisions, args.date, args.force)
    history = prune_history(load_json(history_path, []), run_date, keywords)
    if args.force:
        history = [item for item in history if item.get("first_seen") != args.date]
    posts = load_json(ROOT / input_path, [])
    prepared, pre_rejected = prefilter_posts(posts, keywords, seen_for_run, run_date, history, decisions_for_run)
    semantic_by_id, semantic_metadata = resolve_semantic(prepared, args.semantic_mode, args.semantic_file)
    semantic_metadata["skipped_before_semantic"] = (len(posts) if isinstance(posts, list) else 1) - len(prepared)
    selected, later_rejected = discover_prepared(prepared, keywords, semantic_by_id)
    all_non_selected = pre_rejected + later_rejected
    review_queue, rejected = split_review_items(all_non_selected)
    discovered = {
        "date": args.date,
        "config_version": keywords.get("version"),
        "scoring_version": keywords.get("scoring_version"),
        "config_snapshot": keywords,
        "semantic_metadata": semantic_metadata,
        "selected": selected,
        "review_queue": review_queue,
        "rejected": rejected,
    }
    out = ROOT / "out"
    discovered_path = out / f"{args.date}-discovered.json"
    drafts_path = out / f"{args.date}-drafts.json"
    save_json(discovered_path, discovered)
    content_by_id, content_metadata = resolve_comments(
        selected, product_config, strategy, content_config,
        args.content_mode, args.content_file, ROOT,
    )
    drafts = make_drafts(
        discovered, strategy, product_config, "out/cards", args.date,
        content_config, content_by_id,
    )
    drafts_data = {
        "date": args.date, "drafts": drafts, "review_queue": review_queue,
        "content_metadata": content_metadata,
    }
    save_json(drafts_path, drafts_data)
    adapter = get_adapter(args.mode)
    results = [adapter.process(item) for item in drafts]
    for result in results:
        append_jsonl(ROOT / "state/run_log.jsonl", {"date": args.date, "adapter": args.mode, **result})
    save_json(seen_path, sorted((seen - force_ids) | {item["id"] for item in selected}))
    for item in selected:
        decisions[item["id"]] = build_decision(item, run_date, selected=True, config=keywords)
    for item in all_non_selected:
        if item.get("id") and item["reason"] not in NO_NEW_DECISION_REASONS:
            decisions[item["id"]] = build_decision(item, run_date, config=keywords)
    save_json(decisions_path, decisions)
    history.extend({
        "id": item["id"],
        "author_id": item.get("author_id"),
        "title": item.get("title"),
        "text": item.get("title", "") + item.get("content", ""),
        "canonical_url": item.get("canonical_url"),
        "content_hash": item.get("content_hash"),
        "first_seen": args.date,
    } for item in selected)
    save_json(history_path, history)
    save_json(run_dates_path, sorted(set(run_dates + [args.date])))
    review_path = out / f"{args.date}-review.md"
    report_path = out / f"{args.date}-report.md"
    review_path.write_text(render_queue(drafts_data), encoding="utf-8")
    report_path.write_text(render_report(args.date, discovered, drafts_data, results), encoding="utf-8")
    print(json.dumps({
        "date": args.date,
        "mode": args.mode,
        "new_candidates": len(selected),
        "screening_review_queue": len(review_queue),
        "drafts": len(drafts),
        "semantic_count": semantic_metadata.get("semantic_count", 0),
        "rule_fallback_count": semantic_metadata.get("fallback_count", len(posts)),
        "content_model_count": content_metadata.get("generated_count", 0),
        "content_template_fallback_count": content_metadata.get("fallback_count", len(selected)),
        "external_posted": sum(item.get("external_posted") is True for item in results),
        "review": str(review_path.relative_to(ROOT)),
        "report": str(report_path.relative_to(ROOT)),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
