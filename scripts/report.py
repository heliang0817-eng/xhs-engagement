import argparse
import json
from collections import Counter
from datetime import date
from pathlib import Path

from lib.state import load_json

ROOT = Path(__file__).resolve().parents[1]


def external_sent_on(run_date):
    path = ROOT / "state/sent_log.jsonl"
    if not path.exists():
        return []
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [item for item in records if item.get("date") == run_date and item.get("external_posted") is True]


def render_report(run_date, discovered, drafts_data, adapter_results=None):
    drafts = drafts_data.get("drafts", [])
    rejected = Counter(item["reason"] for item in discovered.get("rejected", []))
    pains = Counter(pain for item in drafts for pain in item.get("pain_points", [item["pain_point"]]))
    bands = Counter(item.get("priority_band", "unknown") for item in drafts)
    sent = external_sent_on(run_date)
    lines = [
        f"# 每日总结｜{run_date}",
        "",
        "> 本报告由 dry-run 流程生成；合成样例不是小红书真实帖子。",
        "",
        "## 数量概览",
        "",
        f"- 新增候选：{len(discovered.get('selected', []))}",
        f"- 筛选复核队列：{len(discovered.get('review_queue', []))}（未生成评论、未永久排除）",
        f"- 评论草稿：{len(drafts)}（每帖 3 种口吻）",
        f"- 优先级分布：{dict(sorted(bands.items()))}（{discovered.get('scoring_version', 'unknown')}，仅为排序分）",
        f"- 配置版本：{discovered.get('config_version', 'unknown')}",
        f"- 语义分析：{discovered.get('semantic_metadata', {}).get('semantic_count', 0)} 条；规则回退：{discovered.get('semantic_metadata', {}).get('fallback_count', 0)} 条；前置跳过：{discovered.get('semantic_metadata', {}).get('skipped_before_semantic', 0)} 条；缓存命中：{discovered.get('semantic_metadata', {}).get('cache_hits', 0)}",
        f"- 内容生成：模型结果 {drafts_data.get('content_metadata', {}).get('generated_count', 0)} 帖；模板回退 {drafts_data.get('content_metadata', {}).get('fallback_count', len(drafts))} 帖；缓存命中：{drafts_data.get('content_metadata', {}).get('cache_hits', 0)}",
        f"- 待人工审：{sum(x['status'] == 'pending_review' for x in drafts)}",
        f"- 已人工批准：{sum(x['status'] == 'approved' for x in drafts)}",
        f"- 风险阻断：{sum(x['status'] == 'blocked' for x in drafts)}",
        f"- **真实外发：{len(sent)}**",
        "",
        "## 淘汰原因",
        "",
    ]
    lines.extend(f"- {reason}：{count}" for reason, count in sorted(rejected.items()))
    if not rejected:
        lines.append("- 无")
    lines.extend(["", "## 筛选复核队列", ""])
    review_items = discovered.get("review_queue", [])
    if not review_items:
        lines.append("- 无")
    for item in review_items:
        lines.append(f"- {item.get('id')}：{item.get('reason')}；{item.get('detail', '')}；未生成评论")
    lines.extend(["", "## 候选与内容", ""])
    for item in drafts:
        variant = item["variants"][item["selected_variant"]]
        lines.extend([
            f"### {item['post_title']}",
            f"- 状态：{item['status']}；优先级：{item.get('priority_score')} / {item.get('priority_band')}；痛点：{', '.join(item.get('pain_points', [item['pain_point']]))}",
            f"- 语义标签：意图 {item.get('intent')}；状态 {item.get('resolution_status')}；来源 {item.get('analysis_source')}；复核 {', '.join(item.get('review_flags', [])) or '无'}",
            f"- 判断依据：{item.get('analysis_basis', {}).get('reason', '')}；原文证据：{' / '.join(item.get('analysis_basis', {}).get('evidence', [])) or '无'}",
            f"- 字段证据：{item.get('analysis_basis', {}).get('field_evidence', {}) or '无'}",
            f"- 评分版本：{item.get('scoring_version', 'unknown')}；评分依据：{'；'.join(item.get('priority_reasons', []))}",
            f"- 数据质量提醒：{', '.join(item.get('normalization_warnings', [])) or '无'}",
            f"- 内容生成：{item.get('content_generation', {}).get('source', 'unknown')}；匹配卖点：{(item.get('product_point') or {}).get('name', '无')}",
            f"- 默认评论：{variant['text']}",
            f"- 回应原文：{' / '.join(variant.get('used_evidence', [])) or '模板回退，无逐字引用'}",
            f"- 配图：{item['image_path']}",
            "",
        ])
    lines.extend(["## 反馈与次日建议", ""])
    feedback = load_json(ROOT / "state/feedback.json", {})
    today_feedback = feedback.get(run_date, [])
    if today_feedback:
        lines.append(f"- 已录入反馈 {len(today_feedback)} 条，需人工判断评论存活与互动质量。")
    else:
        lines.append("- 暂无真实反馈；dry-run 不伪造点赞、回复或转化数据。")
    if pains:
        lines.append("- 痛点分布：" + "、".join(f"{key} {value}" for key, value in pains.items()))
        lines.append("- 次日保留高意图关键词，优先复核数量最多的痛点是否评论过泛。")
    else:
        lines.append("- 今日无新增；检查是否已去重，不重复触达旧帖。")
    semantic_errors = discovered.get("semantic_metadata", {}).get("errors", [])
    if semantic_errors:
        lines.append(f"- 语义异常：{len(semantic_errors)} 条已回退规则；请查看 discovered JSON 的错误明细。")
    content_errors = drafts_data.get("content_metadata", {}).get("errors", [])
    if content_errors:
        lines.append(f"- 内容生成异常：{len(content_errors)} 帖已回退模板；请查看 drafts JSON 的错误明细。")
    if adapter_results:
        lines.append("- 发送适配器：" + str(Counter(item["status"] for item in adapter_results)))
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--discovered", required=True)
    parser.add_argument("--drafts", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    content = render_report(args.date, load_json(ROOT / args.discovered, {}), load_json(ROOT / args.drafts, {}))
    Path(ROOT / args.output).write_text(content, encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()
