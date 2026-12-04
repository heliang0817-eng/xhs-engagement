import argparse
import difflib
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from lib.state import load_json, save_json

ROOT = Path(__file__).resolve().parents[1]


def normalize_post(post, run_date):
    item = dict(post)
    if "days_ago" in item:
        item["published_at"] = (run_date - timedelta(days=int(item["days_ago"]))).isoformat()
    return item


def detect_pain_points(text, rules):
    pains = [name for name, terms in rules.items() if any(term in text for term in terms)]
    return pains or ["general"]


def extract_audience(text):
    age_match = re.search(r"(?<!\d)(\d{1,2})\s*岁", text)
    level_match = re.search(r"(?:level|l|级别|第)?\s*(\d{1,2})\s*(?:级|阶)", text, re.I)
    if not level_match:
        level_match = re.search(r"\b(?:level|l)\s*(\d{1,2})\b", text, re.I)
    return {
        "child_age": int(age_match.group(1)) if age_match else None,
        "book_level": int(level_match.group(1)) if level_match else None,
        "zero_based": "零基础" in text,
    }


def normalized_title(text):
    text = re.sub(r"[\s\W_]+", "", text.lower())
    for word in ["牛津树", "牛津阅读树", "求助", "怎么办", "请问"]:
        text = text.replace(word, "")
    return text


def title_similarity(left, right):
    left, right = normalized_title(left), normalized_title(right)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    left_pairs = {left[i:i + 2] for i in range(max(1, len(left) - 1))}
    right_pairs = {right[i:i + 2] for i in range(max(1, len(right) - 1))}
    union = left_pairs | right_pairs
    bigram_score = len(left_pairs & right_pairs) / len(union) if union else 0.0
    sequence_score = difflib.SequenceMatcher(None, left, right).ratio()
    return max(bigram_score, sequence_score)


def reject(post_id, reason, detail=""):
    return None, {"id": post_id, "reason": reason, "detail": detail}


def classify_post(raw_post, config, seen_ids, run_date, history=None):
    post = normalize_post(raw_post, run_date)
    text = (post.get("title", "") + " " + post.get("content", "")).lower()
    post_id = str(post.get("id", ""))
    if not post_id:
        return reject("", "missing_id")
    if post_id in seen_ids:
        return reject(post_id, "already_seen")
    if not any(term.lower() in text for term in config["required_terms"]):
        return reject(post_id, "not_oxford_reading_tree")
    try:
        published = datetime.strptime(post["published_at"], "%Y-%m-%d").date()
    except (KeyError, ValueError):
        return reject(post_id, "invalid_date")
    age_days = (run_date - published).days
    if age_days < 0 or age_days > int(config["window_days"]):
        return reject(post_id, "outside_30_day_window", f"age_days={age_days}")
    if any(term.lower() in text for term in config["commercial_exclude_terms"]):
        return reject(post_id, "excluded_commercial")
    reopened = any(term in text for term in config["reopened_terms"])
    if any(term.lower() in text for term in config["resolved_terms"]) and not reopened:
        return reject(post_id, "excluded_resolved")

    help_hits = [term for term in config["help_terms"] if term.lower() in text]
    explicit_hits = [term for term in config["explicit_help_terms"] if term.lower() in text]
    pain_points = detect_pain_points(text, config["pain_rules"])
    has_question = any(marker in text for marker in config["question_markers"])
    if not help_hits or (not explicit_hits and not has_question):
        return reject(post_id, "weak_help_intent", "没有明确求助动作或问题句")

    author = post.get("author") or "unknown"
    for old in history or []:
        if old.get("author") == author and old.get("id") != post_id:
            similarity = title_similarity(post.get("title", ""), old.get("title", ""))
            if similarity >= float(config["duplicate_title_threshold"]):
                return reject(post_id, "duplicate_author_content", f"similar_to={old.get('id')}, score={similarity:.2f}")

    post.update({
        "help_hits": help_hits,
        "explicit_help_hits": explicit_hits,
        "pain_points": pain_points,
        "pain_point": pain_points[0],
        "age_days": age_days,
        "reopened": reopened,
        "author": author,
        **extract_audience(text),
    })
    post["priority_score"], post["priority_band"], post["priority_reasons"] = priority_score(post, config)
    post["selection_reason"] = "通过硬门槛；按求助明确度、时效、画像和互动空间排序"
    return post, None


def priority_score(post, config):
    reasons = []
    clarity = 0
    if post["explicit_help_hits"]:
        clarity += 10
        reasons.append("明确求助 +10")
    real_pains = [p for p in post["pain_points"] if p != "general"]
    if real_pains:
        points = min(10, len(real_pains) * 5)
        clarity += points
        reasons.append(f"{len(real_pains)} 个痛点 +{points}")
    if post.get("child_age") is not None:
        clarity += 5
        reasons.append("有年龄信息 +5")
    if post.get("book_level") is not None:
        clarity += 5
        reasons.append("有级别信息 +5")

    freshness = next((band["points"] for band in config["freshness_bands"] if post["age_days"] <= band["max_days"]), 0)
    reasons.append(f"{post['age_days']} 天前 +{freshness}")

    fit = 0
    age = post.get("child_age")
    minimum_age, maximum_age = config["target_age_range"]
    if age is None:
        fit += 5
    elif minimum_age <= age <= maximum_age:
        fit += 10
        reasons.append("年龄在目标范围 +10")
    if post.get("book_level") is not None:
        fit += 5
    text = (post.get("title", "") + post.get("content", "")).lower()
    if any(term.lower() in text for term in config["target_terms"]):
        fit += 5
        reasons.append("阅读场景匹配 +5")

    opportunity = 0
    comments = post.get("comment_count")
    if comments is None:
        opportunity += 8
    elif comments <= 5:
        opportunity += 15
        reasons.append("评论较少 +15")
    elif comments <= 20:
        opportunity += 10
        reasons.append("评论适中 +10")
    else:
        opportunity += 5
        reasons.append("评论较多 +5")
    marketing = post.get("marketing_comment_count")
    if marketing is None:
        opportunity += 5
    elif marketing == 0:
        opportunity += 10
        reasons.append("未见营销占领 +10")
    elif marketing <= 2:
        opportunity += 6
    else:
        reasons.append("营销评论较多 +0")

    score = max(0, min(100, clarity + freshness + fit + opportunity))
    band = "A" if score >= 70 else "B" if score >= 50 else "C"
    return score, band, reasons


def discover(posts, config, seen_ids, run_date, history=None, limit=None):
    selected, rejected = [], []
    for raw in posts:
        chosen, rejected_item = classify_post(raw, config, seen_ids, run_date, history)
        if chosen:
            selected.append(chosen)
        if rejected_item:
            rejected.append(rejected_item)

    selected.sort(key=lambda item: (item["priority_score"], item["published_at"]), reverse=True)
    author_count = {}
    unique = []
    for post in selected:
        author = post.get("author", "unknown")
        author_count[author] = author_count.get(author, 0) + 1
        if author_count[author] > int(config.get("same_author_batch_limit", 1)):
            rejected.append({"id": post["id"], "reason": "same_author_batch", "detail": "同批次只保留该作者最高分帖"})
        else:
            unique.append(post)

    limit = int(config.get("daily_review_limit", 8) if limit is None else limit)
    rejected.extend({"id": item["id"], "reason": "daily_review_limit"} for item in unique[limit:])
    return unique[:limit], rejected


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--date", default=date.today().isoformat())
    args = parser.parse_args()
    run_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    config = load_json(ROOT / "config/keywords.json", {})
    seen = set(load_json(ROOT / "state/seen_posts.json", []))
    history = load_json(ROOT / "state/post_history.json", [])
    posts = load_json(ROOT / args.input, [])
    selected, rejected = discover(posts, config, seen, run_date, history)
    save_json(ROOT / args.output, {"date": args.date, "selected": selected, "rejected": rejected})
    print(json.dumps({"selected": len(selected), "rejected": len(rejected)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
