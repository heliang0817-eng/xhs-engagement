import argparse
import difflib
import hashlib
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from lib.state import load_json, save_json
from semantic import resolve_semantic

ROOT = Path(__file__).resolve().parents[1]
RETRYABLE_REASONS = {"invalid_date", "invalid_record", "same_author_batch", "daily_review_limit"}
NO_NEW_DECISION_REASONS = {"already_seen", "already_decided", "deferred_until_review"}


def text_value(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def normalized_count(value):
    if value is None or value == "":
        return None, False
    if isinstance(value, bool):
        return None, True
    if isinstance(value, (int, float)):
        return (int(value), False) if value >= 0 else (None, True)
    raw = str(value).strip().replace(",", "")
    if raw.isdigit():
        return int(raw), False
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*万", raw)
    if match:
        return int(float(match.group(1)) * 10000), False
    return None, True


def parse_published_at(value, run_date, timezone_name):
    raw = text_value(value).strip()
    if not raw:
        raise ValueError("missing published_at")
    relative = {"今天": 0, "昨天": 1, "前天": 2, "刚刚": 0}
    if raw in relative:
        return run_date - timedelta(days=relative[raw])
    match = re.fullmatch(r"(\d+)\s*(天|小时|分钟)前", raw)
    if match:
        amount, unit = int(match.group(1)), match.group(2)
        return run_date - timedelta(days=amount if unit == "天" else 0)
    chinese_date = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日", raw)
    if chinese_date:
        raw = "-".join(chinese_date.groups())
    raw = raw.replace("/", "-")
    try:
        return date.fromisoformat(raw)
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo:
            parsed = parsed.astimezone(ZoneInfo(timezone_name))
        return parsed.date()
    except ValueError as exc:
        raise ValueError(f"unsupported published_at: {raw}") from exc


def normalize_post(post, run_date, config):
    if not isinstance(post, dict):
        raise ValueError("post must be an object")
    item = dict(post)
    item["id"] = text_value(item.get("id")).strip()
    item["title"] = text_value(item.get("title"))
    item["content"] = text_value(item.get("content"))
    item["author"] = text_value(item.get("author")).strip() or "unknown"
    item["author_id"] = text_value(item.get("author_id")).strip() or None
    item["url"] = text_value(item.get("url"))
    warnings = []
    if not item.get("author_id"):
        warnings.append("missing_stable_author_id")
    for field in ("comment_count", "marketing_comment_count"):
        item[field], invalid = normalized_count(item.get(field))
        if invalid:
            warnings.append(f"invalid_{field}")
        elif item[field] is None:
            warnings.append(f"missing_{field}")
    if not item.get("published_at") and item.get("days_ago") is not None:
        try:
            item["published_at"] = (run_date - timedelta(days=int(item["days_ago"]))).isoformat()
            warnings.append("days_ago_fallback")
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid days_ago") from exc
    item["published_at"] = parse_published_at(
        item.get("published_at"), run_date, config.get("timezone", "Asia/Shanghai")
    ).isoformat()
    item["normalization_warnings"] = warnings
    return item


def detect_pain_points(text, rules):
    pains = [name for name, terms in rules.items() if any(term in text for term in terms)]
    return pains or ["general"]


def extract_audience(text):
    age_match = re.search(r"(?<!\d)(\d{1,2})\s*(?:周岁|岁)", text)
    age = int(age_match.group(1)) if age_match else None
    if age is not None and not 0 < age <= 18:
        age = None
    level_match = re.search(r"(?:level|l|级别|第)?\s*(\d{1,2})\s*(?:级|阶)", text, re.I)
    if not level_match:
        level_match = re.search(r"\b(?:level|l)\s*(\d{1,2})\b", text, re.I)
    level = int(level_match.group(1)) if level_match else None
    if level is not None and not 1 <= level <= 30:
        level = None
    return {"child_age": age, "book_level": level}


def normalized_text(text):
    return re.sub(r"[\s\W_]+", "", text.lower())


def normalized_title(text):
    text = normalized_text(text)
    for word in ["牛津树", "牛津阅读树", "求助", "怎么办", "请问"]:
        text = text.replace(word, "")
    return text


def text_similarity(left, right, normalizer=normalized_text):
    left, right = normalizer(left), normalizer(right)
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


def title_similarity(left, right):
    return text_similarity(left, right, normalized_title)


def content_hash(post):
    value = normalized_text(text_value(post.get("title")) + text_value(post.get("content")))
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if value else ""


def canonical_url(value):
    try:
        parsed = urlsplit(text_value(value).strip())
        return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", ""))
    except ValueError:
        return ""


def is_relevant(text, config):
    if any(term.lower() in text for term in config.get("required_terms", [])):
        return True
    return any(
        re.search(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])", text, re.I)
        for term in config.get("required_word_terms", [])
    )


def is_reopened(text, config):
    return any(re.search(pattern, text, re.I) for pattern in config.get("reopened_patterns", []))


def reject(post_id, reason, detail=""):
    return None, {"id": post_id, "reason": reason, "detail": detail}


def prior_decision_rejection(post_id, decisions, run_date):
    decision = (decisions or {}).get(post_id)
    if not decision:
        return None
    next_review = decision.get("next_review_at")
    if next_review:
        try:
            if run_date >= date.fromisoformat(next_review):
                return None
            return reject(post_id, "deferred_until_review", f"next_review_at={next_review}")
        except ValueError:
            pass
    return reject(post_id, "already_decided", f"decision={decision.get('decision', 'unknown')}")


def classify_post(raw_post, config, seen_ids, run_date, history=None, decisions=None, semantic=None):
    raw_id = text_value(raw_post.get("id")).strip() if isinstance(raw_post, dict) else ""
    if not raw_id:
        return reject("", "missing_id")
    if raw_id in seen_ids:
        return reject(raw_id, "already_seen")
    prior = prior_decision_rejection(raw_id, decisions, run_date)
    if prior:
        return prior
    try:
        post = normalize_post(raw_post, run_date, config)
    except (TypeError, ValueError) as exc:
        return reject(raw_id, "invalid_date" if isinstance(raw_post, dict) else "invalid_record", str(exc))
    post_id = post["id"]
    text = (post["title"] + " " + post["content"]).lower()
    semantic_reliable = bool(semantic and not semantic.get("needs_review"))
    review_flags = list((semantic or {}).get("review_flags", []))
    if semantic:
        if not semantic["is_oxford_related"] and semantic_reliable:
            return reject(post_id, "not_oxford_reading_tree", semantic.get("reason", "semantic"))
    elif not is_relevant(text, config):
        return reject(post_id, "not_oxford_reading_tree")

    published = date.fromisoformat(post["published_at"])
    age_days = (run_date - published).days
    if age_days < 0 or age_days > int(config["window_days"]):
        return reject(post_id, "outside_30_day_window", f"age_days={age_days}")
    if any(term.lower() in text for term in config["commercial_exclude_terms"]):
        return reject(post_id, "excluded_commercial")

    help_hits = [term for term in config["help_terms"] if term.lower() in text]
    explicit_hits = [term for term in config["explicit_help_terms"] if term.lower() in text]
    audience = extract_audience(text)
    if semantic_reliable:
        intent = semantic["intent"]
        resolution_status = semantic["status"]
        if intent == "commercial":
            return reject(post_id, "excluded_commercial", semantic.get("reason", "semantic"))
        if resolution_status == "resolved":
            return reject(post_id, "excluded_resolved", semantic.get("reason", "semantic"))
        if intent != "reading_help":
            return reject(post_id, "weak_help_intent", f"intent={intent}; {semantic.get('reason', '')}")
        explicit_hits = list(dict.fromkeys(explicit_hits + ["semantic_reading_help"]))
        reopened = resolution_status == "reopened"
        analysis_source = "semantic"
    elif semantic:
        intent = semantic["intent"]
        resolution_status = semantic["status"]
        reopened = resolution_status == "reopened"
        analysis_source = "semantic_needs_review"
    else:
        reopened = is_reopened(text, config)
        if any(term.lower() in text for term in config["resolved_terms"]) and not reopened:
            return reject(post_id, "excluded_resolved")
        has_question = any(marker in text for marker in config["question_markers"])
        if not help_hits or (not explicit_hits and not has_question):
            return reject(post_id, "weak_help_intent", "没有明确求助动作或问题句")
        intent = "reading_help"
        resolution_status = "reopened" if reopened else "open"
        analysis_source = "rules"

    pain_points = list(semantic["pain_points"]) if semantic else detect_pain_points(text, config["pain_rules"])
    if semantic:
        if semantic.get("child_age") is not None:
            audience["child_age"] = semantic["child_age"]
        if semantic.get("book_level") is not None:
            audience["book_level"] = semantic["book_level"]

    author_id = post.get("author_id")
    current_hash = content_hash(post)
    current_url = canonical_url(post.get("url"))
    if author_id:
        for old in history or []:
            if old.get("author_id") != author_id or old.get("id") == post_id:
                continue
            if current_url and current_url == old.get("canonical_url"):
                return reject(post_id, "duplicate_author_content", f"same_url={old.get('id')}")
            if current_hash and current_hash == old.get("content_hash"):
                return reject(post_id, "duplicate_author_content", f"same_content={old.get('id')}")
            title_score = title_similarity(post["title"], old.get("title", ""))
            content_score = text_similarity(post["title"] + post["content"], old.get("text", ""))
            if (title_score >= float(config["duplicate_title_threshold"])
                    and content_score >= float(config["duplicate_content_threshold"])):
                detail = f"similar_to={old.get('id')}, title={title_score:.2f}, content={content_score:.2f}"
                return reject(post_id, "duplicate_author_content", detail)

    post.update({
        "help_hits": help_hits,
        "explicit_help_hits": explicit_hits,
        "pain_points": pain_points,
        "pain_point": pain_points[0],
        "age_days": age_days,
        "reopened": reopened,
        "content_hash": current_hash,
        "canonical_url": current_url,
        "intent": intent,
        "resolution_status": resolution_status,
        "analysis_source": analysis_source,
        "semantic_analysis": semantic,
        "semantic_evidence": (semantic or {}).get("evidence", []),
        "review_flags": list(dict.fromkeys(review_flags)),
        **audience,
    })
    scored = priority_score(post, config)
    post["priority_score"] = scored["score"]
    post["priority_band"] = scored["band"]
    post["priority_reasons"] = scored["reasons"]
    post["score_breakdown"] = scored["breakdown"]
    post["scoring_version"] = config.get("scoring_version", "unversioned")
    post["selection_reason"] = "通过确定性边界与语义理解；优先级仅用于排序" if semantic else "通过规则门槛；优先级仅用于排序，不代表质量概率"
    return post, None


def priority_score(post, config):
    clarity_factors = []
    clarity = 0
    if post["explicit_help_hits"]:
        clarity += 10
        clarity_factors.append("明确求助 +10")
    real_pains = [p for p in post["pain_points"] if p != "general"]
    if real_pains:
        points = min(10, len(real_pains) * 5)
        clarity += points
        clarity_factors.append(f"{len(real_pains)} 个痛点 +{points}")
    text = (post.get("title", "") + post.get("content", "")).lower()
    context_hits = [term for term in config.get("context_terms", []) if term.lower() in text]
    if context_hits:
        points = min(10, len(context_hits) * 5)
        clarity += points
        clarity_factors.append(f"具体阅读情境 {len(context_hits)} 项 +{points}")

    freshness = next((band["points"] for band in config["freshness_bands"] if post["age_days"] <= band["max_days"]), 0)
    freshness_factors = [f"{post['age_days']} 天前 +{freshness}"]

    fit, fit_factors = 0, []
    age = post.get("child_age")
    minimum_age, maximum_age = config["target_age_range"]
    if age is None:
        fit += 5
        fit_factors.append("年龄缺失，中性分 +5")
    elif minimum_age <= age <= maximum_age:
        fit += 10
        fit_factors.append("年龄在目标范围 +10")
    else:
        fit_factors.append("年龄不在目标范围 +0")
    if post.get("book_level") is not None:
        fit += 5
        fit_factors.append("有级别信息 +5")
    else:
        fit_factors.append("级别缺失 +0")
    if any(term.lower() in text for term in config["target_terms"]):
        fit += 5
        fit_factors.append("阅读场景匹配 +5")
    else:
        fit_factors.append("未命中目标阅读场景 +0")

    opportunity, opportunity_factors = 0, []
    comments = post.get("comment_count")
    if comments is None:
        opportunity += 8
        opportunity_factors.append("评论数缺失，中性分 +8")
    elif comments <= 5:
        opportunity += 15
        opportunity_factors.append("评论较少 +15")
    elif comments <= 20:
        opportunity += 10
        opportunity_factors.append("评论适中 +10")
    else:
        opportunity += 5
        opportunity_factors.append("评论较多 +5")
    marketing = post.get("marketing_comment_count")
    if marketing is None:
        opportunity += 5
        opportunity_factors.append("营销评论数缺失，中性分 +5")
    elif marketing == 0:
        opportunity += 10
        opportunity_factors.append("未见营销占领 +10")
    elif marketing <= 2:
        opportunity += 6
        opportunity_factors.append("营销评论较少 +6")
    else:
        opportunity_factors.append("营销评论较多 +0")

    breakdown = {
        "clarity": {"score": clarity, "max": 30, "factors": clarity_factors},
        "freshness": {"score": freshness, "max": 25, "factors": freshness_factors},
        "fit": {"score": fit, "max": 20, "factors": fit_factors},
        "opportunity": {"score": opportunity, "max": 25, "factors": opportunity_factors},
    }
    score = max(0, min(100, sum(item["score"] for item in breakdown.values())))
    band = next(
        (name for name, threshold in sorted(config.get("priority_bands", {"A": 70, "B": 50, "C": 0}).items(), key=lambda item: -item[1]) if score >= threshold),
        "C",
    )
    reasons = [f"{name}: {factor}" for name, item in breakdown.items() for factor in item["factors"]]
    return {"score": score, "band": band, "reasons": reasons, "breakdown": breakdown}


def apply_soft_diversity(posts, config):
    cap = int(config.get("primary_pain_soft_cap", 0))
    if cap <= 0:
        return posts
    result = []
    bands = list(dict.fromkeys(post.get("priority_band", "C") for post in posts))
    for band in bands:
        counts, diverse, deferred = {}, [], []
        for post in (item for item in posts if item.get("priority_band", "C") == band):
            primary = post.get("pain_point", "general")
            if counts.get(primary, 0) < cap:
                diverse.append(post)
                counts[primary] = counts.get(primary, 0) + 1
            else:
                deferred.append(post)
        result.extend(diverse + deferred)
    return result


def discover(posts, config, seen_ids, run_date, history=None, limit=None, decisions=None, semantic_by_id=None):
    selected, rejected = [], []
    for raw in posts:
        semantic = (semantic_by_id or {}).get(str(raw.get("id", ""))) if isinstance(raw, dict) else None
        chosen, rejected_item = classify_post(raw, config, seen_ids, run_date, history, decisions, semantic)
        if chosen:
            selected.append(chosen)
        if rejected_item:
            rejected.append(rejected_item)

    selected.sort(key=lambda item: (
        -item["priority_score"],
        -date.fromisoformat(item["published_at"]).toordinal(),
        item["id"],
    ))
    author_count, unique = {}, []
    for post in selected:
        author_id = post.get("author_id")
        if author_id:
            author_count[author_id] = author_count.get(author_id, 0) + 1
            if author_count[author_id] > int(config.get("same_author_batch_limit", 1)):
                rejected.append({"id": post["id"], "reason": "same_author_batch", "detail": "同批次只保留该作者最高分帖；次日可重审"})
                continue
        unique.append(post)

    unique = apply_soft_diversity(unique, config)
    limit = int(config.get("daily_review_limit", 8) if limit is None else limit)
    for index, post in enumerate(unique, 1):
        post["selection_rank"] = index
    rejected.extend({
        "id": item["id"],
        "reason": "daily_review_limit",
        "detail": f"score={item['priority_score']}, band={item['priority_band']}；次日可重审",
    } for item in unique[limit:])
    return unique[:limit], rejected


def build_decision(item, run_date, selected=False):
    reason = "selected" if selected else item["reason"]
    retryable = reason in RETRYABLE_REASONS
    if reason == "outside_30_day_window" and "age_days=-" in item.get("detail", ""):
        retryable = True
    return {
        "decision": reason,
        "decided_at": run_date.isoformat(),
        "next_review_at": (run_date + timedelta(days=1)).isoformat() if retryable else None,
    }


def prune_history(history, run_date, config):
    cutoff = run_date - timedelta(days=int(config.get("history_days", 60)))
    kept = []
    for item in history:
        try:
            if date.fromisoformat(item.get("first_seen", "")) >= cutoff:
                kept.append(item)
        except (TypeError, ValueError):
            continue
    return kept


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--semantic-mode", default="auto", choices=["off", "auto", "openai", "file"])
    parser.add_argument("--semantic-file", default="data/semantic_results.sample.json")
    args = parser.parse_args()
    run_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    config = load_json(ROOT / "config/keywords.json", {})
    seen = set(load_json(ROOT / "state/seen_posts.json", []))
    history = prune_history(load_json(ROOT / "state/post_history.json", []), run_date, config)
    decisions = load_json(ROOT / "state/post_decisions.json", {})
    posts = load_json(ROOT / args.input, [])
    semantic_by_id, semantic_metadata = resolve_semantic(posts, args.semantic_mode, args.semantic_file)
    selected, rejected = discover(posts, config, seen, run_date, history, decisions=decisions, semantic_by_id=semantic_by_id)
    save_json(ROOT / args.output, {
        "date": args.date,
        "config_version": config.get("version"),
        "scoring_version": config.get("scoring_version"),
        "config_snapshot": config,
        "semantic_metadata": semantic_metadata,
        "selected": selected,
        "rejected": rejected,
    })
    print(json.dumps({"selected": len(selected), "rejected": len(rejected)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
