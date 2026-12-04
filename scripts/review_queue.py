import argparse
from datetime import date
from pathlib import Path

from lib.state import load_json, save_json

ROOT = Path(__file__).resolve().parents[1]


def render_queue(data):
    lines = [
        f"# 待人工确认队列｜{data.get('date', '')}",
        "",
        "> 默认 dry-run。本文件只是审稿队列，不代表已发布。逐条选择口吻、核实产品事实并决定是否保留。",
        "",
    ]
    drafts = data.get("drafts", [])
    if not drafts:
        lines.append("今日没有新增候选。")
    for index, item in enumerate(drafts, 1):
        lines.extend([
            f"## {index}. {item['post_title']}",
            "",
            f"- 草稿 ID：`{item['id']}`",
            f"- 原帖：{item['post_url']}（演示样例，非真实链接）",
            f"- 优先级：`{item.get('priority_score')}` / `{item.get('priority_band')}`；痛点：`{', '.join(item.get('pain_points', [item['pain_point']]))}`；状态：`{item['status']}`",
            f"- 语义标签：意图 `{item.get('intent')}`；状态 `{item.get('resolution_status')}`；来源 `{item.get('analysis_source')}`；复核标记 `{', '.join(item.get('review_flags', [])) or '无'}`",
            f"- 判断依据：{item.get('analysis_basis', {}).get('reason', '')}；原文证据：{' / '.join(item.get('analysis_basis', {}).get('evidence', [])) or '规则模式无逐字证据'}",
            f"- 字段证据：{item.get('analysis_basis', {}).get('field_evidence', {}) or '规则模式无字段证据'}",
            f"- 评分版本：`{item.get('scoring_version', 'unknown')}`；评分依据：{'；'.join(item.get('priority_reasons', []))}",
            f"- 数据质量提醒：{', '.join(item.get('normalization_warnings', [])) or '无'}",
            f"- 内容生成：{item.get('content_generation', {}).get('source', 'unknown')}；模型：{item.get('content_generation', {}).get('model') or '无'}",
            f"- 匹配卖点：{(item.get('product_point') or {}).get('name', '无')}；命中情境：{', '.join((item.get('product_point') or {}).get('match_terms', [])) or '痛点匹配'}",
            f"- 配图：`{item['image_path']}`",
            "",
        ])
        for variant_index, variant in enumerate(item["variants"]):
            marker = "（默认候选）" if variant_index == item["selected_variant"] else ""
            lines.append(f"{variant_index + 1}. **{variant['style']}**{marker}：{variant['text']}")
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--approve", help="只批准一个明确指定的草稿 ID")
    args = parser.parse_args()
    path = ROOT / args.input
    data = load_json(path, {})
    if args.approve:
        matches = [item for item in data.get("drafts", []) if item["id"] == args.approve]
        if len(matches) != 1:
            raise SystemExit("草稿 ID 不存在或不唯一")
        if matches[0]["status"] == "blocked":
            raise SystemExit("风险检查未通过，不能批准")
        matches[0]["status"] = "approved"
        save_json(path, data)
    Path(ROOT / args.output).write_text(render_queue(data), encoding="utf-8")
    print({"review_items": len(data.get("drafts", [])), "approved": sum(x["status"] == "approved" for x in data.get("drafts", []))})


if __name__ == "__main__":
    main()
