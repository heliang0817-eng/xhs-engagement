import argparse
import json
from datetime import date, datetime
from pathlib import Path

from discover import discover, prefilter_posts
from lib.state import load_json
from semantic import resolve_semantic

ROOT = Path(__file__).resolve().parents[1]


def evaluate(posts, labels, config, run_date, semantic_by_id=None):
    labeled_posts = [post for post in posts if str(post.get("id")) in labels]
    selected, rejected = discover(labeled_posts, config, set(), run_date, limit=len(labeled_posts), semantic_by_id=semantic_by_id)
    selected_ids = {item["id"] for item in selected}
    actual = {post_id: "select" for post_id in selected_ids}
    actual.update({item["id"]: "review" if item.get("disposition") == "manual_review" else "reject" for item in rejected})
    tp = [post_id for post_id, label in labels.items() if label == "select" and actual.get(post_id) == "select"]
    fp = [post_id for post_id, label in labels.items() if label == "reject" and actual.get(post_id) == "select"]
    fn = [post_id for post_id, label in labels.items() if label == "select" and actual.get(post_id) != "select"]
    tn = [post_id for post_id, label in labels.items() if label == "reject" and actual.get(post_id) == "reject"]
    return {
        "date": run_date.isoformat(),
        "config_version": config.get("version"),
        "labeled_count": len(labels),
        "evaluated_count": len(actual),
        "precision": round(len(tp) / (len(tp) + len(fp)), 4) if tp or fp else None,
        "recall": round(len(tp) / (len(tp) + len(fn)), 4) if tp or fn else None,
        "true_positive": tp,
        "false_positive": fp,
        "false_negative": fn,
        "true_negative": tn,
        "actual_decisions": actual,
    }


def main():
    parser = argparse.ArgumentParser(description="用人工标注评估筛选；示例标签只演示格式，不代表真实效果")
    parser.add_argument("--input", required=True)
    parser.add_argument("--labels", required=True, help="JSON 对象：post_id -> select/reject")
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--output")
    parser.add_argument("--semantic-mode", default="off", choices=["off", "auto", "openai", "file"])
    parser.add_argument("--semantic-file", default="data/semantic_results.sample.json")
    args = parser.parse_args()
    labels = load_json(ROOT / args.labels, {})
    if not labels or any(value not in {"select", "reject"} for value in labels.values()):
        raise SystemExit("labels 必须是非空对象，值只能为 select 或 reject")
    posts = load_json(ROOT / args.input, [])
    if not isinstance(posts, list):
        raise SystemExit("input 必须是帖子数组")
    config = load_json(ROOT / "config/keywords.json", {})
    run_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    labeled_posts = [post for post in posts if isinstance(post, dict) and str(post.get("id")) in labels]
    prepared, pre_rejected = prefilter_posts(labeled_posts, config, set(), run_date)
    semantic_by_id, semantic_metadata = resolve_semantic(prepared, args.semantic_mode, args.semantic_file)
    semantic_metadata["skipped_before_semantic"] = len(pre_rejected)
    result = evaluate(posts, labels, config, run_date, semantic_by_id)
    result["semantic_metadata"] = semantic_metadata
    content = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        path = ROOT / args.output
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content + "\n", encoding="utf-8")
    print(content)


if __name__ == "__main__":
    main()
