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
from lib.config import load_product_config
from lib.state import append_jsonl, load_json, save_json
from media_text import apply_media_results
from report import render_report
from review_queue import render_queue
from send_adapter import get_adapter
from send_state import load_sent_records
from semantic import resolve_semantic

ROOT = Path(__file__).resolve().parents[1]
PROTECTED_FORCE_STATUSES = {
    "approved", "sending", "submitting", "submitted_unverified",
    "submission_unknown", "posted", "awaiting_manual_post", "send_failed",
    "filled_not_posted", "rejected",
}


def apply_mode_defaults(args):
    if args.semantic_mode == "file" and not args.semantic_file:
        args.semantic_file = "data/semantic_results.sample.json"
    if args.content_mode == "file" and not args.content_file:
        args.content_file = "data/comment_results.sample.json"
    return args


def scoped_force_state(seen, decisions, run_date, force=False):
    """Only the requested date is replayable; all other dates keep their state."""
    force_ids = {
        post_id for post_id, decision in decisions.items()
        if decision.get("decided_at") == run_date
    } if force else set()
    return seen - force_ids, {key: value for key, value in decisions.items() if key not in force_ids}, force_ids


def force_replay_block(drafts_data, sent_records, run_date):
    if any(record.get("batch_date", record.get("date")) == run_date for record in sent_records):
        return "existing_send_records"
    protected = [
        item.get("status") for item in drafts_data.get("drafts", [])
        if item.get("status") in PROTECTED_FORCE_STATUSES or item.get("last_send_result")
    ]
    return "existing_review_or_send_state" if protected else None


def write_collection_failure(run_date, collection_metadata):
    out = ROOT / "out"
    discovered = {
        "date": run_date, "selected": [], "review_queue": [], "rejected": [],
        "semantic_metadata": {}, "collection_metadata": collection_metadata,
    }
    drafts_data = {"date": run_date, "drafts": [], "input_source": "collected", "content_metadata": {}}
    save_json(out / f"{run_date}-discovered.json", discovered)
    save_json(out / f"{run_date}-drafts.json", drafts_data)
    review_path = out / f"{run_date}-review.md"
    report_path = out / f"{run_date}-report.md"
    review_path.write_text(render_queue(drafts_data), encoding="utf-8")
    report_path.write_text(render_report(run_date, discovered, drafts_data), encoding="utf-8")
    return review_path, report_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--input")
    parser.add_argument("--collect", action="store_true", help="先用可选 Playwright 检索公开页面，再运行每日流程")
    parser.add_argument("--collect-account", help="复用 xhs_auth.py 保存的登录态")
    parser.add_argument("--collect-headless", action="store_true")
    parser.add_argument("--query", action="append", help="覆盖默认检索词，可重复传入")
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--mode", default="dry_run", choices=["dry_run"], help="每日流程只生成草稿；人工或浏览器发送统一使用 send_comments.py")
    parser.add_argument("--force", action="store_true", help="显式重跑已有日期；默认同一天只生成一个批次")
    parser.add_argument("--semantic-mode", default="auto", choices=["off", "auto", "openai", "file", "host"])
    parser.add_argument("--semantic-file", help="file 模式用合成 fixture；host 模式必须显式指定宿主 AI 输出")
    parser.add_argument("--media-file", help="宿主 AI 媒体理解结果；未指定时读取 data/host_media.local.json（若存在）")
    parser.add_argument("--content-mode", default="auto", choices=["off", "auto", "openai", "file", "host"])
    parser.add_argument("--content-file", help="file 模式用合成 fixture；host 模式必须显式指定宿主 AI 输出")
    args = apply_mode_defaults(parser.parse_args())
    if not args.sample and not args.input and not args.collect:
        parser.error("提供 --sample、--input 或 --collect；本工具不会伪造实时检索")
    if args.collect and (args.sample or args.input):
        parser.error("--collect 不能与 --sample / --input 同时使用")
    run_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    input_path = "data/sample_posts.json" if args.sample else args.input
    run_dates_path = ROOT / "state/run_dates.json"
    run_dates = load_json(run_dates_path, [])
    if args.date in run_dates and not args.force:
        print(json.dumps({"date": args.date, "already_ran": True, "new_candidates": 0, "external_posted": 0}, ensure_ascii=False))
        return
    existing_drafts = load_json(ROOT / "out" / f"{args.date}-drafts.json", {})
    block = force_replay_block(existing_drafts, load_sent_records(ROOT), args.date)
    if block:
        raise SystemExit(f"禁止重新生成该批次：已有审核或发送状态（{block}）。请先按原状态完成处理，不要覆盖后重复发送。")
    collection_metadata = None
    if args.collect:
        from xhs_collect import collect_posts
        discovery_config = load_json(ROOT / "config/discovery.json", {})
        if args.query:
            queries = args.query
        else:
            queries = discovery_config.get("query_channels") or discovery_config.get("queries", [])
        posts, collection_metadata = collect_posts(
            discovery_config, queries, args.collect_account, args.collect_headless,
        )
        input_path = "data/collected_posts.json"
        save_json(ROOT / input_path, posts)
        save_json(ROOT / "data/collected_posts.meta.json", collection_metadata)
        if not posts and collection_metadata.get("status") in {"blocked", "failed"}:
            review_path, report_path = write_collection_failure(args.date, collection_metadata)
            print(json.dumps({
                "date": args.date, "collected": 0, "collection": collection_metadata,
                "retryable": True, "review": str(review_path.relative_to(ROOT)),
                "report": str(report_path.relative_to(ROOT)),
            }, ensure_ascii=False))
            raise SystemExit(2)
    keywords = load_json(ROOT / "config/keywords.json", {})
    strategy = load_json(ROOT / "config/strategy.json", {})
    product_config = load_product_config(ROOT)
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
    media_path = ROOT / (args.media_file or "data/host_media.local.json")
    media_results = load_json(media_path, {}) if media_path.exists() else {}
    posts, applied_media = apply_media_results(posts, media_results)
    prepared, pre_rejected = prefilter_posts(posts, keywords, seen_for_run, run_date, history, decisions_for_run)
    semantic_by_id, semantic_metadata = resolve_semantic(prepared, args.semantic_mode, args.semantic_file)
    semantic_metadata["skipped_before_semantic"] = (len(posts) if isinstance(posts, list) else 1) - len(prepared)
    selected, later_rejected = discover_prepared(prepared, keywords, semantic_by_id, semantic_metadata=semantic_metadata)
    all_non_selected = pre_rejected + later_rejected
    review_queue, rejected = split_review_items(all_non_selected)
    discovered = {
        "date": args.date,
        "config_version": keywords.get("version"),
        "scoring_version": keywords.get("scoring_version"),
        "config_snapshot": keywords,
        "semantic_metadata": semantic_metadata,
        "collection_metadata": collection_metadata,
        "media_applied_count": len(applied_media),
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
        "input_source": "sample" if args.sample else "collected" if args.collect else "imported",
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
        "collection_status": (collection_metadata or {}).get("status"),
        "collected": (collection_metadata or {}).get("collected_count"),
        "drafts": len(drafts),
        "media_applied_count": len(applied_media),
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
