import argparse
from datetime import datetime
from pathlib import Path

from comment_generator import (
    CommentGenerationError, select_voice_profile, validate_conversion_fields, validate_variant,
)
from image_decision import refresh_draft_images
from lib.state import file_lock, load_json, save_json

ROOT = Path(__file__).resolve().parents[1]


def post_source_label(data, item):
    source = data.get("input_source")
    is_sample = source == "sample" or (not source and "example.invalid" in item.get("post_url", ""))
    return "演示样例，非真实链接" if is_sample else "真实采集或人工导入链接，请人工复核"


def render_queue(data):
    lines = [
        f"# 待人工确认队列｜{data.get('date', '')}",
        "",
        "> 默认 dry-run。本文件只是审稿队列，不代表已发布。逐条选择口吻、核实产品事实并决定是否保留。",
        "",
    ]
    drafts = refresh_draft_images(data.get("drafts", []), ROOT)
    if not drafts:
        lines.append("今日没有新增候选。")
    for index, item in enumerate(drafts, 1):
        lines.extend([
            f"## {index}. {item['post_title']}",
            "",
            f"- 草稿 ID：`{item['id']}`",
            f"- 原帖：{item['post_url']}（{post_source_label(data, item)}）",
            f"- 优先级：`{item.get('priority_score')}` / `{item.get('priority_band')}`；痛点：`{', '.join(item.get('pain_points', [item['pain_point']]))}`；状态：`{item['status']}`",
            f"- 语义标签：意图 `{item.get('intent')}`；状态 `{item.get('resolution_status')}`；来源 `{item.get('analysis_source')}`；复核标记 `{', '.join(item.get('review_flags', [])) or '无'}`",
            f"- 判断依据：{item.get('analysis_basis', {}).get('reason', '')}；原文证据：{' / '.join(item.get('analysis_basis', {}).get('evidence', [])) or '规则模式无逐字证据'}",
            f"- 字段证据：{item.get('analysis_basis', {}).get('field_evidence', {}) or '规则模式无字段证据'}",
            f"- 评分版本：`{item.get('scoring_version', 'unknown')}`；评分依据：{'；'.join(item.get('priority_reasons', []))}",
            f"- 数据质量提醒：{', '.join(item.get('normalization_warnings', [])) or '无'}",
            f"- 内容生成：{item.get('content_generation', {}).get('source', 'unknown')}；模型：{item.get('content_generation', {}).get('model') or '无'}",
            f"- 匹配卖点：{(item.get('product_point') or {}).get('name', '无')}；命中情境：{', '.join((item.get('product_point') or {}).get('match_terms', [])) or '痛点匹配'}",
            f"- 配图判断：`{item.get('image_decision', {}).get('status', 'unknown')}`；{item.get('image_note', '未评估')}",
            f"- 配图素材：{item.get('image_path') or '不带图'}；素材 ID：{item.get('image_decision', {}).get('asset_id') or '无'}；动态文件：{item.get('image_decision', {}).get('motion_path') or '无'}",
            "",
        ])
        for variant_index, variant in enumerate(item["variants"]):
            marker = "（默认候选）" if variant_index == item["selected_variant"] else ""
            voice = variant.get("voice") or item.get("voice_profile") or "未标注"
            lines.append(f"{variant_index + 1}. **{variant['style']}**｜口语画像 `{voice}`{marker}：{variant['text']}")
            if variant.get("addressed_detail"):
                suffix = "（人工改写前的生成依据，仅供参考）" if variant.get("conversion_fields_stale") else ""
                lines.append(
                    f"   - 回应链路{suffix}：{variant['addressed_detail']} → {variant.get('diagnosis', '')} → "
                    f"{variant.get('micro_action', '')} → {variant.get('product_bridge', '')} → {variant.get('interest_hook', '')}"
                )
            if variant["violations"] or variant.get("style_flags"):
                lines.append(f"   - 阻断：{', '.join(variant['violations'] + variant.get('style_flags', []))}")
            if variant.get("used_evidence"):
                lines.append(f"   - 回应原文：{' / '.join(variant['used_evidence'])}")
        lines.extend([
            "",
            "- 人工检查：回应原帖 / 产品事实有证据 / 不像硬广 / 配图合规 / 本帖未重复评论",
            "",
        ])
    review_items = data.get("review_queue", [])
    lines.extend(["", "## 筛选复核队列（未生成评论）", ""])
    if not review_items:
        lines.append("无灰色样本。")
    for item in review_items:
        semantic = item.get("semantic_analysis") or {}
        lines.extend([
            f"### {item.get('title') or item.get('id')}",
            f"- 帖子 ID：`{item.get('id')}`；原因：`{item.get('reason')}`",
            f"- 说明：{item.get('detail', '')}",
            f"- 复核标记：{', '.join(item.get('review_flags', [])) or '无'}",
            f"- 语义理由：{semantic.get('reason', '无')}",
            "- 处理要求：人工核对原文与字段证据后再决定入选或排除；当前没有生成评论，也没有形成永久排除。",
            "",
        ])
    return "\n".join(lines)


def find_draft(data, draft_id):
    matches = [item for item in data.get("drafts", []) if item.get("id") == draft_id]
    if len(matches) != 1:
        raise ValueError("草稿 ID 不存在或不唯一")
    return matches[0]


def record_review(draft, action, reason=""):
    draft.setdefault("review_history", []).append({
        "action": action, "selected_variant": draft.get("selected_variant", 0),
        "reason": reason, "timestamp": datetime.now().isoformat(),
    })


def validate_selected_variant(draft, strategy, content_config):
    index = draft.get("selected_variant", 0)
    variant = draft["variants"][index]
    if "post_content" not in draft:
        raise ValueError("草稿缺少原帖正文，证据无法逐字复验；请重新导入原帖或重新生成批次")
    post = {"title": draft.get("post_title", ""), "content": draft.get("post_content", "")}
    try:
        cleaned = validate_variant(
            variant, post, draft.get("product_point"), strategy, content_config,
            allow_generic=not draft.get("product_point") and (
                draft.get("status") == "needs_copy_edit"
                or draft.get("content_generation", {}).get("source") == "human_edited"
            ),
        )
        if content_config.get("require_conversion_fields"):
            validate_conversion_fields(
                cleaned, post, content_config, select_voice_profile(post, content_config), True,
            )
    except CommentGenerationError as exc:
        raise ValueError(f"当前评论未通过校验：{exc}") from exc
    variant.update(cleaned, violations=[], style_flags=[])
    return variant


def select_variant(data, draft_id, variant_number, reason=""):
    draft = find_draft(data, draft_id)
    if draft.get("status") not in {"pending_review", "needs_copy_edit"}:
        raise ValueError("只有待审或待改写草稿可以切换版本；已批准或已发送草稿不可修改")
    if variant_number < 1 or variant_number > len(draft.get("variants", [])):
        raise ValueError("评论版本编号超出范围")
    draft["selected_variant"] = variant_number - 1
    record_review(draft, "select_variant", reason)
    refresh_draft_images(data.get("drafts", []), ROOT)
    return draft


def edit_draft(data, draft_id, text, evidence=None, reason=""):
    draft = find_draft(data, draft_id)
    if draft.get("status") not in {"pending_review", "needs_copy_edit"}:
        raise ValueError("只有待审或待改写草稿可以编辑；已批准或已发送草稿不可修改")
    index = draft.get("selected_variant", 0)
    original = draft["variants"][index]
    candidate = dict(original)
    candidate["text"] = text.strip()
    candidate["conversion_fields_stale"] = True
    if evidence:
        candidate["used_evidence"] = evidence
        if evidence[0]:
            candidate["addressed_detail"] = evidence[0]
    draft["variants"][index] = candidate
    strategy = load_json(ROOT / "config/strategy.json", {})
    content_config = load_json(ROOT / "config/content_strategy.json", {})
    try:
        validate_selected_variant(draft, strategy, content_config)
    except ValueError:
        draft["variants"][index] = original
        raise
    draft["status"] = "pending_review"
    draft.setdefault("content_generation", {})["source"] = "human_edited"
    draft.setdefault("risk_checks", {})["copy_edit_flags"] = []
    draft["risk_checks"]["naturalness_flags"] = []
    record_review(draft, "edit_comment", reason)
    refresh_draft_images(data.get("drafts", []), ROOT)
    return draft


def reject_draft(data, draft_id, reason=""):
    draft = find_draft(data, draft_id)
    if draft.get("status") not in {"pending_review", "needs_copy_edit"}:
        raise ValueError("只有待审或待改写草稿可以拒绝；已批准或已发送草稿须按原状态处理")
    draft["status"] = "rejected"
    record_review(draft, "reject", reason or "人工拒绝")
    return draft


def approve_draft(data, draft_id, strategy=None, content_config=None):
    draft = find_draft(data, draft_id)
    if draft["status"] != "pending_review":
        raise ValueError("只有 pending_review 草稿可批准；待改写、已提交、已发送或失败草稿须按原状态处理，防止重复发送")
    strategy = strategy or load_json(ROOT / "config/strategy.json", {})
    content_config = content_config or load_json(ROOT / "config/content_strategy.json", {})
    validate_selected_variant(draft, strategy, content_config)
    draft["status"] = "approved"
    record_review(draft, "approve")
    return draft


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--draft-id", help="要操作的草稿 ID")
    parser.add_argument("--select-variant", type=int, help="选择评论版本，编号 1～3")
    parser.add_argument("--edit-comment", help="人工改写当前选中版本，改写后重新校验")
    parser.add_argument("--evidence", action="append", help="人工改写对应的逐字原文证据，可重复传入")
    parser.add_argument("--approve", nargs="?", const=True, default=None, help="批准 --draft-id；也兼容旧用法 --approve 草稿ID")
    parser.add_argument("--reject", action="store_true", help="拒绝 --draft-id 指定的草稿")
    parser.add_argument("--reason", default="", help="选择、改写或拒绝原因")
    args = parser.parse_args()
    legacy_id = args.approve if isinstance(args.approve, str) else None
    if args.draft_id and legacy_id and args.draft_id != legacy_id:
        parser.error("--draft-id 与旧式 --approve 草稿ID 不一致")
    draft_id = args.draft_id or legacy_id
    if args.approve is not None and args.reject:
        parser.error("--approve 与 --reject 不能同时使用")
    has_action = any((
        args.select_variant is not None, args.edit_comment is not None,
        args.approve is not None, args.reject,
    ))
    if has_action and not draft_id:
        parser.error("执行审稿操作需要 --draft-id")

    with file_lock(ROOT / "state/send.lock"):
        path = ROOT / args.input
        data = load_json(path, {})
        try:
            if args.select_variant is not None:
                select_variant(data, draft_id, args.select_variant, args.reason)
            if args.edit_comment is not None:
                edit_draft(data, draft_id, args.edit_comment, args.evidence, args.reason)
            if args.reject:
                reject_draft(data, draft_id, args.reason)
            if args.approve is not None:
                approve_draft(data, draft_id)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        refresh_draft_images(data.get("drafts", []), ROOT)
        if has_action:
            save_json(path, data)
        Path(ROOT / args.output).write_text(render_queue(data), encoding="utf-8")
        print({
            "review_items": len(data.get("drafts", [])),
            "approved": sum(x["status"] == "approved" for x in data.get("drafts", [])),
            "needs_copy_edit": sum(x["status"] == "needs_copy_edit" for x in data.get("drafts", [])),
            "rejected": sum(x["status"] == "rejected" for x in data.get("drafts", [])),
        })


if __name__ == "__main__":
    main()
