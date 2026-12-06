import json
from pathlib import Path

ATTEMPT_STATUSES = {
    "submitted_unverified", "submitted_needs_review", "confirmed_posted",
    "posted_by_human_in_browser", "submission_unknown",
}
CONFIRMED_STATUSES = {"confirmed_posted", "posted_by_human_in_browser"}
IN_FLIGHT_STATUSES = {"sending", "submitting"}
UNVERIFIED_STATUSES = {"submitted_unverified", "submitted_needs_review", "submission_unknown"}
# 发送结果状态集合（跨模块共享；新增状态需同步更新各集合）
PENDING_CONFIRMATION_STATUSES = {"submitted_unverified", "awaiting_manual_post"}
FAILURE_STATUSES = {"send_failed", "submission_unknown", "filled_not_posted"}
DRAFT_PASSTHROUGH_STATUSES = PENDING_CONFIRMATION_STATUSES | FAILURE_STATUSES


def record_batch_date(record):
    """Batch date with operation-date fallback for legacy records."""
    return record.get("batch_date", record.get("date"))


def load_sent_records(root):
    path = Path(root) / "state/sent_log.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def is_attempt(record):
    if "submission_attempted" in record:
        return record.get("submission_attempted") is True or record.get("prior_submission_attempted") is True
    return bool(record.get("external_posted") is True or record.get("status") in ATTEMPT_STATUSES)


def is_confirmed(record):
    return bool(record.get("external_posted") is True or record.get("status") in CONFIRMED_STATUSES)


def attempts_on(records, run_date):
    attempts = []
    seen_attempts = set()
    for record in records:
        if record.get("date") != run_date or not is_attempt(record):
            continue
        attempt_id = record.get("attempt_id")
        if attempt_id and attempt_id in seen_attempts:
            continue
        if attempt_id:
            seen_attempts.add(attempt_id)
        attempts.append(record)
    return attempts


def latest_by_draft(records, batch_date=None):
    latest = {}
    for record in records:
        if batch_date is not None and record_batch_date(record) != batch_date:
            continue
        draft_id = record.get("draft_id")
        if draft_id:
            latest[draft_id] = record
    return latest


def latest_post_record(records, draft):
    post_id = draft.get("post_id")
    post_url = (draft.get("post_url") or "").split("#", 1)[0].rstrip("/")
    latest = None
    for record in records:
        record_url = (record.get("post_url") or "").split("#", 1)[0].rstrip("/")
        same_id = bool(post_id and record.get("post_id") == post_id)
        same_url = bool(post_url and record_url == post_url)
        if same_id or same_url:
            latest = record
    return latest


def post_reentry_block(records, draft):
    latest = latest_post_record(records, draft)
    if not latest:
        return None
    status = latest.get("status")
    if is_confirmed(latest):
        return "post_already_confirmed"
    if status in IN_FLIGHT_STATUSES:
        return "post_send_in_progress"
    if status in UNVERIFIED_STATUSES:
        return "post_submission_requires_reconciliation"
    if is_attempt(latest):
        return "post_already_attempted"
    return None


def batch_records(records, batch_date):
    selected = [
        record for record in records
        if record_batch_date(record) == batch_date
    ]
    return list(latest_by_draft(selected).values())


def confirmed_for_batch(records, batch_date):
    return [record for record in batch_records(records, batch_date) if is_confirmed(record)]


def last_attempt_at(records, account_id):
    timestamps = [
        record.get("timestamp") for record in records
        if record.get("account_id") == account_id and is_attempt(record) and record.get("timestamp")
    ]
    return max(timestamps) if timestamps else None
