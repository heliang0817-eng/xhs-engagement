import argparse
from collections import Counter
from datetime import date
from pathlib import Path

from lib.state import load_json
from send_state import (
    record_batch_date,
    PENDING_CONFIRMATION_STATUSES,
    attempts_on, batch_records, confirmed_for_batch, is_confirmed, load_sent_records,
)

ROOT = Path(__file__).resolve().parents[1]


def external_sent_on(run_date):
    return confirmed_for_batch(load_sent_records(ROOT), run_date)


def activity_records(records, activity_date):
    latest = {}
    for record in records:
        if record.get("date") != activity_date:
            continue
        key = (
            record_batch_date(record),
            record.get("draft_id"),
            record.get("attempt_id") or f"manual:{record.get('timestamp', '')}",
        )
        latest[key] = record
    return sorted(latest.values(), key=lambda item: item.get("timestamp", ""))


def render_report(run_date, discovered, drafts_data, adapter_results=None):
    drafts = drafts_data.get("drafts", [])
    rejected = Counter(item["reason"] for item in discovered.get("rejected", []))
    pains = Counter(pain for item in drafts for pain in item.get("pain_points") or [item.get("pain_point") or "general"])
    bands = Counter(item.get("priority_band", "unknown") for item in drafts)
    records = load_sent_records(ROOT)
    actual_records = sorted(batch_records(records, run_date), key=lambda item: item.get("timestamp", ""))
    daily_activity = activity_records(records, run_date)
    sent = [item for item in actual_records if item.get("external_posted") is True]
    pending_confirmation = [item for item in actual_records if item.get("status") in PENDING_CONFIRMATION_STATUSES]
    lines = [
        f"# 每日总结｜{run_date}",
        "",
        "> 数量与发送记录以 state/sent_log.jsonl 的最新状态为准；合成样例不是小红书真实帖子。",
        "",
        "## 数量概览",
        "",
        f"- 新增候选：{len(discovered.get('selected', []))}",
        f"- 筛选复核队列：{len(discovered.get('review_queue', []))}（未生成评论、未永久排除）",
        f"- 评论草稿：{len(drafts)}（每帖 3 种口吻）",
        f"- 优先级分布：{dict(sorted(bands.items()))}（{discovered.get('scoring_version', 'unknown')}，仅为排序分）",
        f"- 配置版本：{discovered.get('config_version', 'unknown')}",
        f"- 实时检索：{(discovered.get('collection_metadata') or {}).get('status', '未启用')}；采集 {(discovered.get('collection_metadata') or {}).get('collected_count', 0)} 帖",
        f"- 语义分析：{discovered.get('semantic_metadata', {}).get('semantic_count', 0)} 条；规则回退：{discovered.get('semantic_metadata', {}).get('fallback_count', 0)} 条；前置跳过：{discovered.get('semantic_metadata', {}).get('skipped_before_semantic', 0)} 条；缓存命中：{discovered.get('semantic_metadata', {}).get('cache_hits', 0)}",
        f"- 内容生成：模型结果 {drafts_data.get('content_metadata', {}).get('generated_count', 0)} 帖；模板回退 {drafts_data.get('content_metadata', {}).get('fallback_count', len(drafts))} 帖；缓存命中：{drafts_data.get('content_metadata', {}).get('cache_hits', 0)}",
        f"- 配图决策：建议配图 {sum(x.get('image_decision', {}).get('image_recommended') is True for x in drafts)}；已匹配真实素材 {sum(x.get('image_decision', {}).get('should_attach') is True for x in drafts)}；缺少匹配素材 {sum(x.get('image_decision', {}).get('status') == 'missing_real_asset' for x in drafts)}；不生成模板信息卡",
        f"- 待人工审：{sum(x['status'] == 'pending_review' for x in drafts)}",
        f"- 待人工改写：{sum(x['status'] == 'needs_copy_edit' for x in drafts)}",
        f"- 已人工拒绝：{sum(x['status'] == 'rejected' for x in drafts)}",
        f"- 已人工批准：{sum(x['status'] == 'approved' for x in drafts)}",
        f"- 风险阻断：{sum(x['status'] == 'blocked' for x in drafts)}",
        f"- **确认发送并可见：{len(sent)}**",
        f"- 已提交或人工发布待确认：{len(pending_confirmation)}",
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
    lines.extend(["", "## 实际发送记录", ""])
    if not actual_records:
        lines.append("- 暂无发送记录；草稿和 dry-run 不计为已发送。")
    for record in actual_records:
        title = (record.get("post_title") or record.get("post_id") or "未知帖子").replace("\r", " ").replace("\n", " ")
        comment = (record.get("comment") or "（记录缺失评论内容）").replace("\r", " ").replace("\n", " ")
        lines.extend([
            f"### {title}",
            f"- 状态：{record.get('status')}；账号：{record.get('account_id')}；时间：{record.get('timestamp', '未知')}",
            f"- 帖子：{record.get('post_url')}",
            f"- 最终评论：{comment}",
            f"- 配图：{record.get('image_asset_id') or '无'}；动态文件：{record.get('motion_path') or '无'}",
        ])
        if record.get("note") or record.get("error"):
            lines.append(f"- 备注：{record.get('note') or record.get('error')}")
        lines.append("")
    lines.extend(["## 当日实际发送活动（按操作日期）", ""])
    if not daily_activity:
        lines.append("- 当天无真实发送或补记活动。")
    else:
        lines.extend([
            f"- 实际提交尝试：{len(attempts_on(records, run_date))}",
            f"- 当天确认可见：{sum(is_confirmed(item) for item in daily_activity)}",
            f"- 待确认：{sum(item.get('status') in PENDING_CONFIRMATION_STATUSES for item in daily_activity)}",
            f"- 结果未知：{sum(item.get('status') == 'submission_unknown' for item in daily_activity)}",
            "",
        ])
        for record in daily_activity:
            lines.extend([
                f"- {record.get('timestamp', '未知')}｜{record.get('post_title') or record.get('post_id')}｜账号 {record.get('account_id')}｜{record.get('status')}｜批次 {record.get('batch_date', record.get('date'))}｜全自动 {record.get('full_auto', False)}",
                f"  - 帖子：{record.get('post_url')}",
                f"  - 评论：{record.get('comment')}",
                f"  - 审计：口吻 {record.get('voice_profile') or '未标注'}｜版本 {record.get('variant_style') or '未标注'}｜prompt {record.get('prompt_version') or '未标注'}｜卖点 {record.get('product_point_id') or '无'}",
                f"  - 证据链路：{' / '.join(record.get('used_evidence', [])) or '未记录'}｜回应细节 {record.get('addressed_detail') or '未记录'}｜小动作 {record.get('micro_action') or '未记录'}",
                f"  - 配图：{record.get('image_asset_id') or '无'}",
            ])
        lines.append("")
    lines.extend(["## 候选与内容（包含未发送草稿）", ""])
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
            f"- 配图决策：{item.get('image_decision', {}).get('status', 'unknown')}；{item.get('image_note', '未评估')}",
            f"- 配图素材：{item.get('image_path') or '不带图'}；素材 ID：{item.get('image_decision', {}).get('asset_id') or '无'}",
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
    collection_errors = (discovered.get("collection_metadata") or {}).get("errors", [])
    if collection_errors:
        lines.append(f"- 检索异常：{len(collection_errors)} 条；请查看 collected_posts.meta.json，未把阻断页面当作实时检索成功。")
    semantic_errors = discovered.get("semantic_metadata", {}).get("errors", [])
    if semantic_errors:
        lines.append(f"- 语义异常：{len(semantic_errors)} 条已回退规则；请查看 discovered JSON 的错误明细。")
    content_errors = drafts_data.get("content_metadata", {}).get("errors", [])
    if content_errors:
        lines.append(f"- 内容生成异常：{len(content_errors)} 帖已回退模板；请查看 drafts JSON 的错误明细。")
    if adapter_results:
        lines.append("- 发送适配器：" + str(Counter(item["status"] for item in adapter_results)))
    return "\n".join(lines) + "\n"


def write_default_report(run_date):
    if not run_date:
        return False
    discovered_path = ROOT / "out" / f"{run_date}-discovered.json"
    drafts_path = ROOT / "out" / f"{run_date}-drafts.json"
    records = load_sent_records(ROOT)
    has_activity = any(record.get("date") == run_date for record in records)
    if not has_activity and (not discovered_path.exists() or not drafts_path.exists()):
        return False
    output = ROOT / "out" / f"{run_date}-report.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    content = render_report(run_date, load_json(discovered_path, {}), load_json(drafts_path, {}))
    output.write_text(content, encoding="utf-8")
    return True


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
