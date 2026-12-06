import argparse
from datetime import date
from pathlib import Path

from comment_generator import (
    SOFT_FLAG_PREFIXES, check_comment, eligible_points, naturalness_flags, resolve_comments,
    select_product_point, select_voice_profile, variant_similarity_flags,
)
from image_decision import refresh_draft_images
from lib.config import load_product_config
from lib.state import load_json, save_json
from media_text import analysis_text

ROOT = Path(__file__).resolve().parents[1]

OPENERS = {
    "pronunciation": "发音这块先别急着每个音都纠，能听懂、愿意继续读也很重要。",
    "follow_reading": "不开口时可以先把「必须跟读」改成「先听熟，再选一句试试」。",
    "persistence": "读不下去时先减量，别急着用往前刷级证明进度。",
    "general": "先把具体卡住的地方拆开看，比单纯加量更有用。",
}


def verified_point(product_config):
    points = eligible_points(product_config)
    return points[0]["text"] if points else ""


def product_sentence(product_config, post=None, content_config=None):
    name = product_config.get("product_name", "奇奇学 TappReading")
    if post is not None:
        point = select_product_point(post, product_config, content_config)
        point_text = point["text"] if point else ""
    else:
        point_text = verified_point(product_config)
    if point_text:
        return f"{name}也可以列入对比，{point_text}。"
    return f"也可以顺带了解下{name}，先看看它的阅读方式是否适合你们家，再决定。"


def template_evidence(post):
    source = analysis_text(post)
    semantic = [value for value in post.get("semantic_evidence", []) if value and value in source]
    if semantic:
        return list(dict.fromkeys(semantic))[:2]
    title = post.get("title", "").strip()
    if title:
        return [title]
    content = post.get("content", "").strip()
    return [content[:80]] if content else []


def make_variants(post, product_config, content_config=None):
    pains = post.get("pain_points", [post.get("pain_point", "general")])
    primary = post.get("pain_point") or (pains[0] if pains else "general")
    opener = OPENERS.get(primary, OPENERS["general"])
    product = product_sentence(product_config, post, content_config)
    reopened = post.get("resolution_status") == "reopened"
    status_note = "之前有过改善、最近又反复，先别急着加量，找回能接受的节奏更重要。" if reopened else "这种情况确实挺磨人的。"
    secondary_names = {"pronunciation": "发音压力", "follow_reading": "不开口", "persistence": "坚持问题", "general": "阅读卡点"}
    secondary = next((secondary_names.get(pain) for pain in pains if pain != primary and pain in secondary_names), "")
    secondary_note = f"除了{secondary_names.get(primary, '阅读卡点')}，还伴随着{secondary}，可以先处理最容易松动的一环。" if secondary else "看起来不一定是孩子不配合，可能目标一下太大了。"
    context = []
    if post.get("child_age") is not None:
        context.append(f"孩子 {post['child_age']} 岁")
    if post.get("book_level") is not None:
        context.append(f"读到 Level {post['book_level']}")
    context_note = f"{'，'.join(context)}的话，先把目标拆小一点。" if context else ""
    evidence = template_evidence(post)
    voice = select_voice_profile(post, content_config)
    structure = {
        "voice": voice,
        "addressed_detail": evidence[0] if evidence else "",
        "diagnosis": f"主要困难是{secondary_names.get(primary, '阅读卡点')}，先把目标拆小一点。",
        "micro_action": opener,
        "product_bridge": product,
        "interest_hook": "合不合适可以自己对照后再决定。",
    }
    texts = [
        ("resonance", f"{status_note}{opener}{product}"),
        ("breakdown", f"{secondary_note}{context_note}{opener}{product}不合适就换。"),
        ("light_suggestion", f"{opener}{product}合不合适，看过再定就行。"),
    ]
    return [
        {"style": style, "text": text, "used_evidence": list(evidence), **structure}
        for style, text in texts
    ]


def make_drafts(discovered, strategy, product_config, card_dir, run_date, content_config=None, content_by_id=None):
    content_config = content_config or load_json(ROOT / "config/content_strategy.json", {})
    content_by_id = content_by_id or {}
    drafts = []
    for post in discovered.get("selected", []):
        generated = content_by_id.get(post["id"])
        variants = generated["variants"] if generated else make_variants(post, product_config, content_config)
        checks, style_checks = [], []
        for variant in variants:
            violations = check_comment(variant["text"], strategy)
            flags = naturalness_flags(variant["text"], content_config)
            variant["violations"] = violations
            variant["style_flags"] = flags
            checks.extend(violations)
            style_checks.extend(flags)
        similarity_checks = variant_similarity_flags(variants, content_config)
        if generated:
            style_checks.extend(similarity_checks)
            copy_edit_checks = []
        else:
            copy_edit_checks = ["template_requires_human_copy_edit"] + similarity_checks
            if any(not variant.get("used_evidence") for variant in variants):
                copy_edit_checks.append("template_evidence_missing")
        # 软性自然度提示（v3）只展示不阻断：不影响 blocked 状态判定
        hard_style_checks = [f for f in style_checks if not f.startswith(SOFT_FLAG_PREFIXES)]
        # 模板路径强制人工改写，长度类提示指导改写即可，不升级为 blocked；模型生成路径仍硬性拦截
        length_flags = {"comment_not_concise", "comment_too_thin"}
        if generated:
            blocking = checks or hard_style_checks
        else:
            blocking = checks or [f for f in hard_style_checks if f not in length_flags]
        status = "blocked" if blocking else "pending_review" if generated else "needs_copy_edit"
        point = select_product_point(post, product_config, content_config)
        drafts.append({
            "id": f"draft-{post['id']}",
            "post_id": post["id"],
            "post_title": post["title"],
            "post_content": post.get("content", ""),
            "post_url": post["url"],
            "pain_point": post["pain_point"],
            "pain_points": post.get("pain_points", [post["pain_point"]]),
            "priority_score": post.get("priority_score"),
            "priority_band": post.get("priority_band"),
            "priority_reasons": post.get("priority_reasons", []),
            "score_breakdown": post.get("score_breakdown", {}),
            "scoring_version": post.get("scoring_version"),
            "normalization_warnings": post.get("normalization_warnings", []),
            "intent": post.get("intent", "reading_help"),
            "resolution_status": post.get("resolution_status", "open"),
            "analysis_source": post.get("analysis_source", "rules"),
            "review_flags": post.get("review_flags", []),
            "analysis_basis": {
                "reason": (post.get("semantic_analysis") or {}).get("reason", "规则标签"),
                "evidence": post.get("semantic_evidence", []),
                "field_evidence": post.get("semantic_field_evidence", {}),
                "confidence": (post.get("semantic_analysis") or {}).get("confidence"),
                "child_age": post.get("child_age"),
                "book_level": post.get("book_level"),
            },
            "content_generation": {
                "source": generated.get("provider", "template_fallback") if generated else "template_fallback",
                "model": generated.get("model") if generated else None,
                "prompt_version": generated.get("prompt_version") if generated else None,
            },
            "voice_profile": generated.get("voice_profile") if generated else select_voice_profile(post, content_config),
            "product_point": {
                "id": point["id"], "name": point["name"], "source_type": point["source_type"],
                "evidence": point["evidence"], "match_terms": point["match_terms"],
                "allowed_claims": point.get("allowed_claims", []),
                "forbidden_claims": point.get("forbidden_claims", []),
            } if point else None,
            "status": status,
            "selected_variant": 0,
            "variants": variants,
            "external_posted": False,
            "risk_checks": {
                "banned_or_fabricated_claims": sorted(set(checks)),
                "naturalness_flags": sorted(set(hard_style_checks)),
                "naturalness_notes": sorted(set(style_checks) - set(hard_style_checks)),
                "copy_edit_flags": copy_edit_checks,
                "product_point_verified": bool(point),
                "semantic_review_required": bool(post.get("review_flags")),
                "requires_human_review": True,
            },
        })
    # Image selection intentionally runs after comment generation and safety checks.
    # card_dir remains in the signature for CLI compatibility; no fallback card is created.
    return refresh_draft_images(drafts, ROOT)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--card-dir", default="out/cards")
    parser.add_argument("--content-mode", default="auto", choices=["off", "auto", "openai", "file"])
    parser.add_argument("--content-file", default="data/comment_results.sample.json")
    args = parser.parse_args()
    discovered = load_json(ROOT / args.input, {})
    strategy = load_json(ROOT / "config/strategy.json", {})
    product_config = load_product_config(ROOT)
    content_config = load_json(ROOT / "config/content_strategy.json", {})
    content_by_id, content_metadata = resolve_comments(
        discovered.get("selected", []), product_config, strategy, content_config,
        args.content_mode, args.content_file, ROOT,
    )
    drafts = make_drafts(
        discovered, strategy, product_config, args.card_dir, args.date,
        content_config, content_by_id,
    )
    save_json(ROOT / args.output, {
        "date": args.date, "drafts": drafts, "content_metadata": content_metadata,
    })
    print({"drafts": len(drafts), "blocked": sum(item["status"] == "blocked" for item in drafts)})


if __name__ == "__main__":
    main()
