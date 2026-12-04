import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from lib.state import load_json, save_json

ROOT = Path(__file__).resolve().parents[1]


def normalize_post(post, run_date):
    item = dict(post)
    if "days_ago" in item:
        item["published_at"] = (run_date - timedelta(days=int(item["days_ago"]))).isoformat()
    return item


def pain_point(text, rules):
    for name, terms in rules.items():
        if any(term in text for term in terms):
            return name
    return "general"


def classify_post(raw_post, config, seen_ids, run_date):
    post = normalize_post(raw_post, run_date)
    text = (post.get("title", "") + " " + post.get("content", "")).lower()
    post_id = str(post.get("id", ""))
    if not post_id:
        return None, {"id": "", "reason": "missing_id"}
    if post_id in seen_ids:
        return None, {"id": post_id, "reason": "already_seen"}
    if not any(term.lower() in text for term in config["required_terms"]):
        return None, {"id": post_id, "reason": "not_oxford_reading_tree"}
    try:
        published = datetime.strptime(post["published_at"], "%Y-%m-%d").date()
    except (KeyError, ValueError):
        return None, {"id": post_id, "reason": "invalid_date"}
    age = (run_date - published).days
    if age < 0 or age > int(config["window_days"]):
        return None, {"id": post_id, "reason": "outside_30_day_window"}
    if any(term.lower() in text for term in config["exclude_terms"]):
        return None, {"id": post_id, "reason": "excluded_ad_or_resolved"}
    hits = [term for term in config["help_terms"] if term.lower() in text]
    score = len(hits)
    if score < int(config["minimum_score"]):
        return None, {"id": post_id, "reason": "weak_help_intent"}
    post.update({
        "score": score,
        "matched_help_terms": hits,
        "pain_point": pain_point(text, config["pain_rules"]),
        "selection_reason": "近 30 天、牛津树相关、求助意图明确",
    })
    return post, None


def discover(posts, config, seen_ids, run_date):
    selected, rejected = [], []
    for raw in posts:
        chosen, rejected_item = classify_post(raw, config, seen_ids, run_date)
        if chosen:
            selected.append(chosen)
        if rejected_item:
            rejected.append(rejected_item)
    selected.sort(key=lambda item: (-item["score"], item["published_at"]), reverse=False)
    return selected, rejected


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--date", default=date.today().isoformat())
    args = parser.parse_args()
    run_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    config = load_json(ROOT / "config/keywords.json", {})
    seen = set(load_json(ROOT / "state/seen_posts.json", []))
    posts = load_json(ROOT / args.input, [])
    selected, rejected = discover(posts, config, seen, run_date)
    limit = int(load_json(ROOT / "config/strategy.json", {}).get("daily_review_limit", 8))
    overflow = selected[limit:]
    selected = selected[:limit]
    rejected.extend({"id": item["id"], "reason": "daily_review_limit"} for item in overflow)
    save_json(ROOT / args.output, {"date": args.date, "selected": selected, "rejected": rejected})
    print(json.dumps({"selected": len(selected), "rejected": len(rejected)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
