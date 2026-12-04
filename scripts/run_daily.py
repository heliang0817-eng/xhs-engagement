import argparse
import json
from datetime import date, datetime
from pathlib import Path

from discover import discover
from draft import make_drafts
from lib.state import append_jsonl, load_json, save_json
from report import render_report
from review_queue import render_queue
from send_adapter import get_adapter

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--input")
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--mode", default="dry_run", choices=["dry_run", "manual", "browser"])
    parser.add_argument("--force", action="store_true", help="显式重跑已有日期；默认同一天只生成一个批次")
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
    seen_path = ROOT / "state/seen_posts.json"
    history_path = ROOT / "state/post_history.json"
    seen = set(load_json(seen_path, []))
    history = load_json(history_path, [])
    posts = load_json(ROOT / input_path, [])
    selected, rejected = discover(posts, keywords, seen, run_date, history)
    discovered = {"date": args.date, "selected": selected, "rejected": rejected}
    out = ROOT / "out"
    discovered_path = out / f"{args.date}-discovered.json"
    drafts_path = out / f"{args.date}-drafts.json"
    save_json(discovered_path, discovered)
    drafts = make_drafts(discovered, strategy, product_config, "out/cards", args.date)
    drafts_data = {"date": args.date, "drafts": drafts}
    save_json(drafts_path, drafts_data)
    adapter = get_adapter(args.mode)
    results = [adapter.process(item) for item in drafts]
    for result in results:
        append_jsonl(ROOT / "state/run_log.jsonl", {"date": args.date, "adapter": args.mode, **result})
    save_json(seen_path, sorted(seen | {item["id"] for item in selected}))
    history.extend({
        "id": item["id"], "author": item.get("author"), "title": item.get("title"), "first_seen": args.date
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
        "drafts": len(drafts),
        "external_posted": sum(item.get("external_posted") is True for item in results),
        "review": str(review_path.relative_to(ROOT)),
        "report": str(report_path.relative_to(ROOT)),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
