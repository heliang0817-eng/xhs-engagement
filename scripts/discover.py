import argparse
import difflib
import hashlib
import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from lib.state import load_json, save_json
from media_text import analysis_text, media_understanding_status, normalize_media
from semantic import PROMPT_VERSION, resolve_semantic

ROOT = Path(__file__).resolve().parents[1]
DATE_PATTERN = re.compile(
    r"(?:20\d{2}(?:[-/.]\d{1,2}[-/.]\d{1,2}|年\d{1,2}月\d{1,2}日?)|"
    r"\d{1,2}(?:[-/.]\d{1,2}|月\d{1,2}日?)|今天|昨天|前天|刚刚|一周前|"
    r"\d+\s*(?:天|周|小时|分钟)前)"
)
MANUAL_REVIEW_REASONS = {
    "duplicate_id_batch", "semantic_needs_review", "rule_semantic_conflict",
    "weak_help_intent_review", "ask_resource_review", "commercial_decision_review",
}
RETRYABLE_REASONS = {"invalid_date", "invalid_record", "same_author_batch", "daily_review_limit", *MANUAL_REVIEW_REASONS}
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
        try:
            return (int(value), False) if value >= 0 else (None, True)
        except (OverflowError, ValueError):
            return None, True
    raw = str(value).strip().replace(",", "")
    if raw.isdigit():
        return int(raw), False
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*万", raw)
    if match:
        return int(float(match.group(1)) * 10000), False
    return None, True


def strip_date_prefix(value):
    raw = text_value(value).strip()
    for prefix in ("编辑于", "发布于", "发表于"):
        if raw.startswith(prefix):
            raw = raw[len(prefix):].strip()
    return raw


def parse_published_at(value, run_date, timezone_name):
    raw = strip_date_prefix(value)
    if not raw:
        raise ValueError("missing published_at")
    # 小红书详情页相对时间常带时刻，如「昨天 13:24」「3天前 20:10」；
    # 时刻不影响帖龄，剥离后再按相对词解析，避免最新求助帖被误判 invalid_date。
    raw = re.sub(r"\s+\d{1,2}:\d{2}(?::\d{2})?$", "", raw).strip()
    relative = {"今天": 0, "昨天": 1, "前天": 2, "刚刚": 0, "一周前": 7}
    if raw in relative:
        return run_date - timedelta(days=relative[raw])
    match = re.fullmatch(r"(\d+)\s*(天|周|小时|分钟)前", raw)
    if match:
        amount, unit = int(match.group(1)), match.group(2)
        days = amount * 7 if unit == "周" else amount if unit == "天" else 0
        return run_date - timedelta(days=days)
    chinese_date = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日?", raw)
    if chinese_date:
        return date(*map(int, chinese_date.groups()))
    raw = raw.replace("/", "-").replace(".", "-")
    short_chinese = re.fullmatch(r"(\d{1,2})月(\d{1,2})日?", raw)
    short_numeric = re.fullmatch(r"(\d{1,2})-(\d{1,2})", raw)
    short_match = short_chinese or short_numeric
    if short_match:
        month, day = map(int, short_match.groups())
        candidate = date(run_date.year, month, day)
        if candidate > run_date and (candidate - run_date).days > 31:
            candidate = date(run_date.year - 1, month, day)
        return candidate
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
    item = normalize_media(post)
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
    item["published_at"] = parse_published_at(item.get("published_at"), run_date, config.get("timezone", "Asia/Shanghai")).isoformat()
    if "published_at_source" in post:
        item["published_at_source"] = text_value(post.get("published_at_source")) or "unknown"
    else:
        # 无来源字段＝人工导入或历史输入，宽容放行并提示。
        item["published_at_source"] = "legacy_input"
    if item["published_at_source"] in {"unknown", "text_guess"}:
        warnings.append("published_date_unverifiable")
    if media_understanding_status(item) == "not_understood":
        warnings.append("media_not_understood")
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


TITLE_NOISE_WORDS = ["牛津树", "牛津阅读树", "求助", "怎么办", "请问"]


def load_title_noise_words():
    """Category/brand words stripped from titles before similarity comparison."""
    config = load_json(ROOT / "config/keywords.json", {})
    return config.get("title_noise_words", TITLE_NOISE_WORDS)


def normalized_title(text):
    text = normalized_text(text)
    for word in load_title_noise_words():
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
    value = normalized_text(analysis_text(post))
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
    return any(re.search(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])", text, re.I) for term in config.get("required_word_terms", []))


def is_reopened(text, config):
    return any(re.search(pattern, text, re.I) for pattern in config.get("reopened_patterns", []))


def reject(post_id, reason, detail="", post=None):
    item = {"id": post_id, "reason": reason, "detail": detail, "disposition": "reject"}
    if isinstance(post, dict):
        item.update({"title": post.get("title", ""), "url": post.get("url", ""), "published_at": post.get("published_at"), "content_hash": content_hash(post)})
    return item


def manual_review(post, reason, detail="", semantic=None):
    item = reject(text_value(post.get("id")).strip(), reason, detail, post)
    item.update({
        "disposition": "manual_review", "content": post.get("content", ""),
        "normalization_warnings": post.get("normalization_warnings", []),
        "semantic_analysis": semantic, "review_flags": (semantic or {}).get("review_flags", []),
    })
    return item


def decision_signature(config):
    return {
        "config_version": config.get("version"), "scoring_version": config.get("scoring_version"),
        "prompt_version": PROMPT_VERSION, "semantic_model": os.environ.get("SEMANTIC_MODEL", ""),
    }


def prior_decision_rejection(post_id, decisions, run_date, current_hash="", config=None):
    decision = (decisions or {}).get(post_id)
    if not decision:
        return None, False
    next_review = decision.get("next_review_at")
    if next_review:
        try:
            if run_date >= date.fromisoformat(next_review):
                return None, True
            return reject(post_id, "deferred_until_review", f"next_review_at={next_review}"), False
        except ValueError:
            pass
    if current_hash and decision.get("content_hash") and current_hash != decision["content_hash"]:
        return None, True
    if decision.get("decision") != "selected" and config:
        current = decision_signature(config)
        version_changed = any(decision.get(key) is not None and decision.get(key) != value for key, value in current.items())
        if version_changed:
            return None, True
    return reject(post_id, "already_decided", f"decision={decision.get('decision', 'unknown')}"), False


def historical_duplicate(post, history, config):
    author_id = post.get("author_id")
    current_hash = post.get("content_hash")
    current_url = post.get("canonical_url")
    for old in history or []:
        if old.get("id") == post["id"]:
            continue
        same_author = bool(author_id and old.get("author_id") == author_id)
        if current_url and current_url == old.get("canonical_url"):
            return reject(post["id"], "duplicate_author_content" if same_author else "duplicate_content", f"same_url={old.get('id')}", post)
        if current_hash and current_hash == old.get("content_hash"):
            return reject(post["id"], "duplicate_author_content" if same_author else "duplicate_content", f"same_content={old.get('id')}", post)
        if not same_author:
            continue
        title_score = title_similarity(post["title"], old.get("title", ""))
        content_score = text_similarity(post["title"] + post["content"], old.get("text", ""))
        if title_score >= float(config["duplicate_title_threshold"]) and content_score >= float(config["duplicate_content_threshold"]):
            detail = f"similar_to={old.get('id')}, title={title_score:.2f}, content={content_score:.2f}"
            return reject(post["id"], "duplicate_author_content", detail, post)
    return None


def prefilter_posts(posts, config, seen_ids, run_date, history=None, decisions=None):
    """Run cheap deterministic gates before any model call."""
    if not isinstance(posts, list):
        return [], [reject("", "invalid_record", "input must be a list")]
    id_counts = {}
    for raw in posts:
        if isinstance(raw, dict):
            raw_id = text_value(raw.get("id")).strip()
            if raw_id:
                id_counts[raw_id] = id_counts.get(raw_id, 0) + 1
    prepared, rejected = [], []
    for raw in posts:
        if not isinstance(raw, dict):
            rejected.append(reject("", "invalid_record", "post must be an object"))
            continue
        raw_id = text_value(raw.get("id")).strip()
        if not raw_id:
            rejected.append(reject("", "missing_id"))
            continue
        if id_counts.get(raw_id, 0) > 1:
            rejected.append(manual_review(raw, "duplicate_id_batch", "同批次 ID 不唯一，整组隔离，未调用语义模型"))
            continue
        try:
            post = normalize_post(raw, run_date, config)
        except (TypeError, ValueError) as exc:
            rejected.append(reject(raw_id, "invalid_date", str(exc), raw))
            continue
        post["content_hash"] = content_hash(post)
        post["canonical_url"] = canonical_url(post.get("url"))
        prior, allow_reprocess = prior_decision_rejection(raw_id, decisions, run_date, post["content_hash"], config)
        if prior:
            rejected.append(prior)
            continue
        if raw_id in seen_ids and not allow_reprocess:
            rejected.append(reject(raw_id, "already_seen", post=post))
            continue
        published = date.fromisoformat(post["published_at"])
        age_days = (run_date - published).days
        if post.get("published_at_source") in {"unknown", "text_guess"}:
            # 时效性是硬规则：采集层无法验证发布日期的帖子不允许当作新帖入选。
            rejected.append(reject(raw_id, "published_date_unverifiable", f"source={post.get('published_at_source')}", post))
            continue
        if age_days < 0 or age_days > int(config["window_days"]):
            rejected.append(reject(raw_id, "outside_30_day_window", f"age_days={age_days}", post))
            continue
        post["age_days"] = age_days
        duplicate = historical_duplicate(post, history, config)
        if duplicate:
            rejected.append(duplicate)
            continue
        prepared.append(post)

    by_hash = {}
    for post in prepared:
        if post["content_hash"]:
            by_hash.setdefault(post["content_hash"], []).append(post)
    duplicate_ids = set()
    for group in by_hash.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda item: (-date.fromisoformat(item["published_at"]).toordinal(), item["id"]))
        keeper = group[0]
        for post in group[1:]:
            duplicate_ids.add(post["id"])
            rejected.append(reject(post["id"], "duplicate_content_batch", f"duplicate_of={keeper['id']}", post))
    prepared = [post for post in prepared if post["id"] not in duplicate_ids]
    return prepared, rejected


def detect_commercial(text, config):
    lowered = text.lower()
    strong = [term for term in config.get("commercial_exclude_terms", []) if term.lower() in lowered]
    weak_hits = [term for term in config.get("weak_commercial_terms", []) if term.lower() in lowered]
    context_hits = [term for term in config.get("commercial_context_terms", []) if term.lower() in lowered]
    if weak_hits and context_hits:
        strong.extend(weak_hits)
    return list(dict.fromkeys(strong)), weak_hits, context_hits


def classify_post(post, config, semantic=None):
    post_id = post["id"]
    text = analysis_text(post).lower()
    noise_hits = [term for term in config.get("noise_terms", []) if term.lower() in text]
    if noise_hits and not any(term in text for term in config["required_terms"]):
        # 仅靠 ORT 缩写命中相关性、又带游戏/噪音词的帖子，不是亲子阅读内容。
        return None, reject(post_id, "not_oxford_reading_tree", f"noise={noise_hits}", post)
    if semantic and semantic.get("is_oxford_related") is False:
        # 语义判定不相关（无论置信度）：直接拒绝，不占复核池。
        return None, reject(post_id, "semantic_not_related", semantic.get("reason", "not related"), post)
    if semantic and semantic.get("confidence") == "low":
        # 低置信语义结果质量不足，保持人工隔离，不直接入选。
        return None, manual_review(post, "semantic_needs_review", "低置信语义结果，待人工确认", semantic)
    # 语义不确定（uncertain）或字段证据不全：不再进复核池，按弱互动入选。
    semantic_reliable = bool(semantic)
    rule_relevant = is_relevant(text, config)
    if semantic_reliable and not semantic["is_oxford_related"]:
        if rule_relevant:
            return None, manual_review(post, "rule_semantic_conflict", "规则命中品类词，但语义判断不相关", semantic)
        return None, reject(post_id, "not_oxford_reading_tree", semantic.get("reason", "semantic"), post)
    if not semantic_reliable and not rule_relevant:
        return None, reject(post_id, "not_oxford_reading_tree", post=post)

    commercial_hits, weak_hits, _context_hits = detect_commercial(text, config)
    decision_hits = [term for term in config.get("decision_terms", []) if term in text]
    if weak_hits and not commercial_hits:
        warnings = post.setdefault("normalization_warnings", [])
        warning = "weak_commercial_signal:" + ",".join(weak_hits)
        if warning not in warnings:
            warnings.append(warning)
    decision_weak_commercial = False
    recovered_decision_hits = []
    if commercial_hits:
        if decision_hits:
            # 决策期家长帖弱商业信号并存（如"纠结中，闲置还是留着"）：决策词视为互动意图，直接入选并标记。
            recovered_decision_hits = list(dict.fromkeys(decision_hits))
            decision_weak_commercial = True
        elif semantic_reliable and semantic["intent"] == "reading_help":
            return None, manual_review(post, "rule_semantic_conflict", f"商业词={commercial_hits}，但语义判断为阅读求助", semantic)
        else:
            return None, reject(post_id, "excluded_commercial", f"terms={commercial_hits}", post)

    help_hits = [term for term in config["help_terms"] if term.lower() in text]
    explicit_hits = [term for term in config["explicit_help_terms"] if term.lower() in text]
    if recovered_decision_hits:
        help_hits = list(dict.fromkeys(help_hits + recovered_decision_hits))
        explicit_hits = list(dict.fromkeys(explicit_hits + recovered_decision_hits))
    audience = extract_audience(text)
    rule_reopened = is_reopened(text, config)
    rule_resolved = any(term.lower() in text for term in config["resolved_terms"]) and not rule_reopened
    if semantic_reliable:
        intent = semantic["intent"]
        resolution_status = semantic["status"]
        if resolution_status == "resolved":
            if rule_reopened:
                return None, manual_review(post, "rule_semantic_conflict", "规则识别为复发，语义判断为已解决", semantic)
            return None, reject(post_id, "excluded_resolved", semantic.get("reason", "semantic"), post)
        if rule_resolved and intent == "reading_help":
            return None, manual_review(post, "rule_semantic_conflict", "规则命中已解决，语义判断仍为求助", semantic)
        if intent == "commercial":
            return None, reject(post_id, "excluded_commercial", semantic.get("reason", "semantic"), post)
        if intent not in ("reading_help", "uncertain", "sharing"):
            return None, reject(post_id, "weak_help_intent", f"intent={intent}; {semantic.get('reason', '')}", post)
        if intent in ("uncertain", "sharing"):
            # 语义相关但意图不明（教程/经验/咨询类）：按弱互动入选，不再复核或拒绝。
            analysis_source = "semantic_weak_interest"
            explicit_hits = list(dict.fromkeys(explicit_hits + ["semantic_weak_interest"]))
        else:
            explicit_hits = list(dict.fromkeys(explicit_hits + ["semantic_reading_help"]))
            analysis_source = "semantic"
        reopened = resolution_status == "reopened"
    else:
        reopened = rule_reopened
        if rule_resolved:
            return None, reject(post_id, "excluded_resolved", post=post)
        has_question = any(marker in text for marker in config["question_markers"])
        ask_hits = [term for term in config.get("ask_terms", []) if term in text]
        share_hits = [term for term in config.get("share_terms", []) if term in text]
        if decision_hits:
            # 决策期家长帖：正在纠结要不要读/怎么选的家庭是目标用户，直接入选。
            intent = "reading_help"
            resolution_status = "reopened" if reopened else "open"
            analysis_source = "rules_decision"
            help_hits = list(dict.fromkeys(help_hits + decision_hits))
            explicit_hits = list(dict.fromkeys(explicit_hits + decision_hits))
        elif ask_hits and not help_hits:
            # 求资源/求购也是互动对象：视为求助入选。
            intent = "reading_help"
            resolution_status = "reopened" if reopened else "open"
            analysis_source = "ask_resource"
            help_hits = list(dict.fromkeys(help_hits + ask_hits))
            explicit_hits = list(dict.fromkeys(explicit_hits + ask_hits))
        elif not help_hits or (not explicit_hits and not has_question):
            # 弱求助但仍有阅读语境（问句、教程/经验词）：按弱互动入选，不再复核或拒绝。
            if has_question or share_hits or decision_hits:
                intent = "reading_help"
                resolution_status = "reopened" if reopened else "open"
                analysis_source = "weak_interest"
                help_hits = list(dict.fromkeys(help_hits + (share_hits or decision_hits or ["weak_intent"])))
                explicit_hits = list(dict.fromkeys(explicit_hits + decision_hits))
            else:
                return None, reject(post_id, "weak_help_intent", "没有明确求助动作或问题句", post)
        else:
            intent = "reading_help"
            resolution_status = "reopened" if reopened else "open"
            analysis_source = "rules"

    pain_points = list(semantic["pain_points"]) if semantic_reliable else detect_pain_points(text, config["pain_rules"])
    primary_pain = semantic["primary_pain_point"] if semantic_reliable else pain_points[0]
    if semantic_reliable:
        if semantic.get("child_age") is not None:
            audience["child_age"] = semantic["child_age"]
        if semantic.get("book_level") is not None:
            audience["book_level"] = semantic["book_level"]
    # 意图分桶：核心目标是求助帖，排序层按 target > decision > backup 字典序分桶。
    if intent == "reading_help":
        intent_class = "target"
    elif decision_hits:
        intent_class = "decision"
    else:
        intent_class = "backup"
    post = dict(post)
    post.update({
        "help_hits": help_hits, "explicit_help_hits": explicit_hits, "pain_points": pain_points,
        "pain_point": primary_pain, "reopened": reopened, "intent": intent,
        "intent_class": intent_class,
        "resolution_status": resolution_status, "analysis_source": analysis_source,
        "semantic_analysis": semantic, "semantic_evidence": (semantic or {}).get("evidence", []),
        "semantic_field_evidence": (semantic or {}).get("field_evidence", {}),
        "context_specificity": (semantic or {}).get("context_specificity"),
        "reading_scene": (semantic or {}).get("reading_scene"), "review_flags": [], **audience,
        "decision_weak_commercial": decision_weak_commercial,
    })
    scored = priority_score(post, config)
    post["priority_score"] = scored["score"]
    post["priority_band"] = scored["band"]
    post["priority_reasons"] = scored["reasons"]
    post["score_breakdown"] = scored["breakdown"]
    post["fit_flags"] = scored["fit_flags"]
    post["scoring_version"] = config.get("scoring_version", "unversioned")
    if decision_weak_commercial:
        post["selection_reason"] = "决策期家长帖（弱商业信号并存），已标记供评论时回避交易话题"
    elif semantic_reliable:
        post["selection_reason"] = "通过确定性边界与语义理解；优先级仅用于排序"
    else:
        post["selection_reason"] = "通过规则门槛；优先级仅用于排序，不代表质量概率"
    return post, None


def priority_score(post, config):
    clarity_factors, clarity = [], 0
    if post["explicit_help_hits"]:
        clarity += 10
        clarity_factors.append("明确求助 +10")
    real_pains = [p for p in post["pain_points"] if p != "general"]
    if real_pains:
        points = min(10, len(real_pains) * 5)
        clarity += points
        clarity_factors.append(f"{len(real_pains)} 个痛点 +{points}")
    text = analysis_text(post).lower()
    if post.get("context_specificity"):
        if post["context_specificity"] == "specific":
            clarity += 10
            clarity_factors.append("语义识别为具体阅读情境 +10")
        else:
            clarity_factors.append("语义未识别出具体阅读情境 +0")
    else:
        context_hits = [term for term in config.get("context_terms", []) if term.lower() in text]
        if context_hits:
            points = min(10, len(context_hits) * 5)
            clarity += points
            clarity_factors.append(f"规则命中具体阅读情境 {len(context_hits)} 项 +{points}")
    freshness = next((band["points"] for band in config["freshness_bands"] if post["age_days"] <= band["max_days"]), 0)
    freshness_factors = [f"{post['age_days']} 天前 +{freshness}"]
    fit, fit_factors, fit_flags = 0, [], []
    age = post.get("child_age")
    minimum_age, maximum_age = config["target_age_range"]
    if age is None:
        fit += 5
        fit_factors.append("年龄缺失，中性分 +5")
    elif minimum_age <= age <= maximum_age:
        fit += 10
        fit_factors.append("年龄在当前目标范围 +10")
    else:
        fit_flags.append("outside_target_age")
        fit_factors.append("年龄不在当前目标范围 +0，优先级封顶 C")
    level = post.get("book_level")
    supported_levels = config.get("supported_book_levels", [])
    if level is not None and supported_levels and level not in supported_levels:
        fit_flags.append("unsupported_book_level")
        fit_factors.append("级别不在已验证产品覆盖范围 +0，优先级封顶 C")
    elif level is not None:
        fit += 5
        fit_factors.append("级别在已验证覆盖范围 +5" if supported_levels else "有级别信息 +5（不代表已验证产品覆盖）")
    else:
        fit_factors.append("级别缺失 +0")
    if post.get("reading_scene"):
        if post["reading_scene"] in config.get("target_reading_scenes", []):
            fit += 5
            fit_factors.append("语义识别阅读场景匹配 +5")
        else:
            fit_factors.append("语义识别阅读场景不匹配或不确定 +0")
    elif any(term.lower() in text for term in config["target_terms"]):
        fit += 5
        fit_factors.append("规则命中阅读场景 +5")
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
    band = next((name for name, threshold in sorted(config.get("priority_bands", {"A": 70, "B": 50, "C": 0}).items(), key=lambda item: -item[1]) if score >= threshold), "C")
    if fit_flags and band != "C":
        band = config.get("out_of_fit_band_cap", "C")
        fit_factors.append(f"产品适配存疑，优先级调整为 {band}")
    reasons = [f"{name}: {factor}" for name, item in breakdown.items() for factor in item["factors"]]
    return {"score": score, "band": band, "reasons": reasons, "breakdown": breakdown, "fit_flags": fit_flags}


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


def annotate_semantic_failures(rejected, semantic_metadata):
    metadata = semantic_metadata or {}
    if metadata.get("mode") not in {"auto", "openai"}:
        return rejected
    errors = {
        error.get("id"): error for error in metadata.get("errors", [])
        if error.get("id")
    }
    for item in rejected:
        error = errors.get(item.get("id"))
        if not error or item.get("disposition") == "manual_review":
            continue
        item["analysis_source"] = "rules_after_semantic_error"
        item["semantic_failure"] = {
            "mode": metadata.get("mode"),
            "model": metadata.get("model"),
            "error": error.get("error", "unknown_semantic_error"),
        }
    return rejected


INTENT_BUCKET_ORDER = {"target": 0, "decision": 1, "backup": 2}


def discover_prepared(prepared, config, semantic_by_id=None, limit=None, semantic_metadata=None):
    selected, rejected = [], []
    for post in prepared:
        chosen, rejected_item = classify_post(post, config, (semantic_by_id or {}).get(post["id"]))
        if chosen:
            selected.append(chosen)
        if rejected_item:
            rejected.append(rejected_item)
    # 分桶字典序：求助帖永远排在决策帖、弱互动帖前面；桶内按分数 → 新鲜度 → ID。
    selected.sort(key=lambda item: (
        INTENT_BUCKET_ORDER.get(item.get("intent_class", "backup"), 2),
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
                rejected.append(reject(post["id"], "same_author_batch", "同批次只保留该作者最高分帖；次日可重审", post))
                continue
        unique.append(post)
    unique = apply_soft_diversity(unique, config)
    limit = int(config.get("daily_review_limit", 8) if limit is None else limit)
    for index, post in enumerate(unique, 1):
        post["selection_rank"] = index
    rejected.extend(reject(item["id"], "daily_review_limit", f"score={item['priority_score']}, band={item['priority_band']}；次日可重审", item) for item in unique[limit:])
    return unique[:limit], annotate_semantic_failures(rejected, semantic_metadata)


def discover(posts, config, seen_ids, run_date, history=None, limit=None, decisions=None, semantic_by_id=None):
    prepared, rejected = prefilter_posts(posts, config, seen_ids, run_date, history, decisions)
    selected, later_rejected = discover_prepared(prepared, config, semantic_by_id, limit)
    return selected, rejected + later_rejected


def build_decision(item, run_date, selected=False, config=None):
    reason = "selected" if selected else item["reason"]
    retryable = reason in RETRYABLE_REASONS or bool(item.get("semantic_failure"))
    if reason == "outside_30_day_window" and "age_days=-" in item.get("detail", ""):
        retryable = True
    decision = {
        "decision": reason, "decided_at": run_date.isoformat(),
        "next_review_at": (run_date + timedelta(days=1)).isoformat() if retryable else None,
        "content_hash": item.get("content_hash") or content_hash(item),
    }
    if item.get("analysis_source"):
        decision["analysis_source"] = item["analysis_source"]
    if item.get("semantic_failure"):
        decision["semantic_failure"] = item["semantic_failure"]
    if config:
        decision.update(decision_signature(config))
    return decision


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


def split_review_items(items):
    review_queue = [item for item in items if item.get("disposition") == "manual_review"]
    rejected = [item for item in items if item.get("disposition") != "manual_review"]
    return review_queue, rejected


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--semantic-mode", default="auto", choices=["off", "auto", "openai", "file", "host"])
    parser.add_argument("--semantic-file", help="file 模式用合成 fixture；host 模式必须显式指定宿主 AI 输出")
    args = parser.parse_args()
    if args.semantic_mode == "file" and not args.semantic_file:
        args.semantic_file = "data/semantic_results.sample.json"
    run_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    config = load_json(ROOT / "config/keywords.json", {})
    seen = set(load_json(ROOT / "state/seen_posts.json", []))
    history = prune_history(load_json(ROOT / "state/post_history.json", []), run_date, config)
    decisions = load_json(ROOT / "state/post_decisions.json", {})
    posts = load_json(ROOT / args.input, [])
    prepared, pre_rejected = prefilter_posts(posts, config, seen, run_date, history, decisions)
    semantic_by_id, semantic_metadata = resolve_semantic(prepared, args.semantic_mode, args.semantic_file)
    semantic_metadata["skipped_before_semantic"] = (len(posts) if isinstance(posts, list) else 1) - len(prepared)
    selected, later_rejected = discover_prepared(prepared, config, semantic_by_id, semantic_metadata=semantic_metadata)
    review_queue, rejected = split_review_items(pre_rejected + later_rejected)
    save_json(ROOT / args.output, {
        "date": args.date, "config_version": config.get("version"), "scoring_version": config.get("scoring_version"),
        "config_snapshot": config, "semantic_metadata": semantic_metadata, "selected": selected,
        "review_queue": review_queue, "rejected": rejected,
    })
    print(json.dumps({"selected": len(selected), "review_queue": len(review_queue), "rejected": len(rejected)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
