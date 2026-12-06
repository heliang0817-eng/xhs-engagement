import argparse
import json
from datetime import datetime
from pathlib import Path

from lib.state import append_jsonl, file_lock, load_json, save_json
from send_state import (
    IN_FLIGHT_STATUSES, UNVERIFIED_STATUSES, is_attempt, is_confirmed,
    latest_by_draft, load_sent_records,
)
from xhs_auth import AUTH_FAILURE_STATUSES

ROOT = Path(__file__).resolve().parents[1]


def reconciliation_error(draft, last, target_status):
    if not last or last.get("status") == "dry_run":
        return "该草稿没有发送或人工发布记录，不能直接补记结果"
    previous_status = last.get("status")
    if is_confirmed(last) or draft.get("status") == "posted":
        return "该草稿已确认发送，不能重新批准、换号或重复发送"
    if target_status == "approved":
        if previous_status in UNVERIFIED_STATUSES | IN_FLIGHT_STATUSES or is_attempt(last):
            return "已提交或结果未知的草稿不能直接重新批准；先核验原帖并补记 comment_invisible"
        if previous_status not in {"comment_invisible", "send_failed", "filled_not_posted", "awaiting_manual_post"} | AUTH_FAILURE_STATUSES:
            return f"当前状态 {previous_status} 不允许重新批准"
    if target_status == "send_failed" and (
        previous_status in UNVERIFIED_STATUSES | IN_FLIGHT_STATUSES or is_attempt(last)
    ):
        return "已点击或结果未知时不能改记为普通失败；请核验后补记可见或不可见"
    return None


def reconcile(data, draft, target_status, account_id, previous, last, note, now):
    confirmed = target_status == "confirmed_posted"
    variant = draft["variants"][draft.get("selected_variant", 0)]
    image_decision = draft.get("image_decision", {})
    record = {
        "date": now.date().isoformat(),
        "batch_date": data.get("date", now.date().isoformat()),
        "timestamp": now.isoformat(),
        "attempt_id": last.get("attempt_id"),
        "mode": "manual_reconciliation",
        "account_id": account_id,
        "draft_id": draft["id"],
        "post_id": draft["post_id"],
        "post_title": draft.get("post_title"),
        "post_url": draft["post_url"],
        "comment": previous.get("comment") or variant["text"],
        "image_asset_id": previous.get("image_asset_id") if previous else image_decision.get("asset_id"),
        "image_path": previous.get("image_path") if previous else draft.get("image_path"),
        "motion_path": previous.get("motion_path") if previous else image_decision.get("motion_path"),
        "status": target_status,
        "external_posted": confirmed,
        "submission_attempted": False,
        "prior_submission_attempted": is_attempt(last) or last.get("submission_attempted") is True,
        "note": note,
    }
    draft["external_posted"] = confirmed
    draft["last_send_result"] = {
        "attempt_id": last.get("attempt_id"),
        "account_id": account_id,
        "status": target_status,
        "external_posted": confirmed,
        "submission_attempted": False,
        "prior_submission_attempted": record["prior_submission_attempted"],
        "timestamp": record["timestamp"],
    }
    if confirmed:
        draft["status"] = "posted"
    elif target_status == "approved":
        draft["status"] = "approved"
    elif target_status == "comment_invisible":
        draft["status"] = "blocked"
    else:
        draft["status"] = "send_failed"
    return record


def main():
    parser = argparse.ArgumentParser(description="补记人工发布或可见性确认；不会操作浏览器")
    parser.add_argument("--drafts", required=True)
    parser.add_argument("--draft-id", required=True)
    parser.add_argument("--status", required=True, choices=["confirmed_posted", "comment_invisible", "send_failed", "approved"])
    parser.add_argument("--account", help="默认沿用上次分配的账号；已有记录时不允许换号")
    parser.add_argument("--note", default="")
    args = parser.parse_args()

    with file_lock(ROOT / "state/send.lock"):
        path = ROOT / args.drafts
        data = load_json(path, {})
        matches = [item for item in data.get("drafts", []) if item.get("id") == args.draft_id]
        if len(matches) != 1:
            raise SystemExit("草稿 ID 不存在或不唯一")
        draft = matches[0]
        batch_date = data.get("date")
        previous = latest_by_draft(load_sent_records(ROOT), batch_date).get(args.draft_id, {})
        last = draft.get("last_send_result") or previous
        error = reconciliation_error(draft, last, args.status)
        if error:
            raise SystemExit(error)
        assigned_account = last.get("account_id") or draft.get("assigned_account_id")
        if args.account and assigned_account and args.account != assigned_account:
            raise SystemExit("该草稿已分配或尝试使用原账号，不能通过补记换号；如需更正日志请保留原记录并另行审计")
        account_id = assigned_account or args.account
        if not account_id:
            raise SystemExit("无法确定账号，请显式提供 --account")

        record = reconcile(
            data, draft, args.status, account_id, previous, last, args.note, datetime.now(),
        )
        append_jsonl(ROOT / "state/sent_log.jsonl", record)
        save_json(path, data)

        from report import write_default_report
        write_default_report(batch_date)
        write_default_report(record["date"])
        print(json.dumps({"draft_id": args.draft_id, "status": args.status, "external_posted": record["external_posted"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
