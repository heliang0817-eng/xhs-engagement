import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from accounts import load_accounts
from automation import full_auto_block, load_automation, prepare_full_auto_drafts
from image_decision import refresh_draft_images
from lib.state import append_jsonl, file_lock, load_json, save_json
from rotation import account_pool_status, select_account
from send_adapter import get_adapter
from send_state import DRAFT_PASSTHROUGH_STATUSES, FAILURE_STATUSES, is_confirmed, load_sent_records, post_reentry_block
from xhs_auth import AUTH_FAILURE_STATUSES, AccountAuthError

MODE_DRY_RUN = "dry_run"
MODE_BROWSER = "browser"
ROOT = Path(__file__).resolve().parents[1]


def blocked_by_demo_image(draft):
    decision = draft.get("demo_image_decision") or {}
    if decision.get("publishable") is False or decision.get("asset_type") == "official_screenshot":
        return decision.get("publish_block_reason", "demo_image_not_publishable")
    image = draft.get("image_decision") or {}
    if image.get("asset_type") == "official_screenshot" or image.get("publishable") is False:
        return "demo_image_not_publishable"
    return None


def mark_account_risk(account_id):
    _disable_account(account_id, health="restricted", cooldown_days=7)


def mark_account_auth_issue(account_id, status):
    _disable_account(account_id, health=status)


def _disable_account(account_id, health, cooldown_days=None):
    """Disable an account after a risk/auth event; recovery stays a manual step."""
    path = ROOT / "config/accounts.local.json"
    data = load_accounts()
    for account in data.get("accounts", []):
        if account["id"] == account_id:
            account["enabled"] = False
            account["health"] = health
            if cooldown_days:
                account["cooldown_until"] = (date.today() + timedelta(days=cooldown_days)).isoformat()
    save_json(path, data)


def refresh_report(batch_date, activity_dates=()):
    from report import write_default_report
    targets = {batch_date, *activity_dates} if batch_date else set(activity_dates)
    for target in sorted(item for item in targets if item):
        write_default_report(target)


def build_record(draft, batch_date, mode, account, with_image, attempt_id, now, full_auto=False):
    variant = draft["variants"][draft.get("selected_variant", 0)]
    image_decision = draft.get("image_decision", {})
    return {
        "date": now.date().isoformat(),
        "batch_date": batch_date,
        "timestamp": now.isoformat(),
        "attempt_id": attempt_id,
        "mode": mode,
        "full_auto": full_auto,
        "account_id": account["id"],
        "draft_id": draft["id"],
        "post_id": draft["post_id"],
        "post_title": draft.get("post_title"),
        "post_url": draft["post_url"],
        "comment": variant["text"],
        "selected_variant": draft.get("selected_variant", 0),
        "variant_style": variant.get("style"),
        "voice_profile": draft.get("voice_profile") or variant.get("voice"),
        "used_evidence": variant.get("used_evidence", []),
        "addressed_detail": variant.get("addressed_detail"),
        "diagnosis": variant.get("diagnosis"),
        "micro_action": variant.get("micro_action"),
        "product_bridge": variant.get("product_bridge"),
        "interest_hook": variant.get("interest_hook"),
        "prompt_version": draft.get("content_generation", {}).get("prompt_version"),
        "content_source": draft.get("content_generation", {}).get("source"),
        "product_point_id": (draft.get("product_point") or {}).get("id"),
        "image_asset_id": image_decision.get("asset_id") if with_image else None,
        "image_path": draft.get("image_path") if with_image else None,
        "motion_path": image_decision.get("motion_path") if with_image else None,
    }


def process_sends(args):
    drafts_path = ROOT / args.drafts
    data = load_json(drafts_path, {})
    strategy = load_json(ROOT / "config/strategy.json", {})
    full_auto = getattr(args, "full_auto", False)
    full_auto_summary = None
    effective_limit = args.limit
    if full_auto:
        automation_config = load_automation(ROOT)
        reasons = full_auto_block(automation_config, args.mode, args.confirm)
        if reasons:
            raise PermissionError("全自动模式未满足启用条件：" + ", ".join(reasons))
        effective_limit = min(args.limit, int(automation_config.get("max_posts_per_run", 1)))
        full_auto_summary = prepare_full_auto_drafts(
            data, strategy, load_json(ROOT / "config/content_strategy.json", {}),
            automation_config, max_posts=effective_limit,
        )
        save_json(drafts_path, data)
        strategy = {
            **strategy,
            "_full_auto_authorized": True,
            "browser": {**strategy.get("browser", {}), "auto_submit": True},
        }
    if getattr(args, "auto_submit", False):
        if not args.confirm:
            raise PermissionError("--auto-submit 自动点击发送按钮必须与 --confirm 同用。")
        # 单条 UI 显式授权：仅本进程内存注入，不写 automation 配置，不放开额度
        strategy = {
            **strategy,
            "_full_auto_authorized": True,
            "browser": {**strategy.get("browser", {}), "auto_submit": True},
        }
    refresh_draft_images(data.get("drafts", []), ROOT)
    approved = [item for item in data.get("drafts", []) if item.get("status") == "approved"]
    target_draft_id = getattr(args, "draft_id", None)
    if target_draft_id:
        approved = [item for item in approved if item["id"] == target_draft_id]
    if full_auto:
        auto_ids = set(full_auto_summary["auto_approved"])
        approved = [item for item in approved if item["id"] in auto_ids]
    approved = approved[: effective_limit]
    if not approved:
        summary = {"processed": 0, "reason": "no_approved_drafts", "full_auto": full_auto_summary}
        print(json.dumps(summary, ensure_ascii=False))
        return summary

    adapter = get_adapter(args.mode)

    records = load_sent_records(ROOT)
    pool_status = account_pool_status(
        load_accounts(), strategy, records, datetime.now(), enforce=args.mode in {MODE_BROWSER, MODE_DRY_RUN},
    )
    results = []
    blocked = []
    used_accounts = []
    simulation_warnings = []
    batch_date = data.get("date", date.today().isoformat())

    for draft in approved:
        demo_block = blocked_by_demo_image(draft)
        if demo_block:
            blocked = [demo_block]
            break
        if args.mode != MODE_DRY_RUN:
            duplicate = post_reentry_block(records, draft)
            if duplicate:
                blocked = [duplicate]
                break

        started_at = datetime.now()
        assigned_account = draft.get("assigned_account_id")
        if args.mode != MODE_DRY_RUN and assigned_account and args.account != "auto" and args.account != assigned_account:
            blocked = ["draft_already_assigned_to_another_account"]
            break
        requested_account = assigned_account if args.mode != MODE_DRY_RUN and assigned_account else args.account
        account, reasons = select_account(
            requested_account, strategy, records, started_at, enforce=args.mode in {MODE_BROWSER, MODE_DRY_RUN},
        )
        if account is None:
            if args.mode == MODE_BROWSER:
                blocked = reasons
                break
            account = {"id": args.account if args.account != "auto" else "dry-run-demo", "enabled": False, "daily_limit": 0}
            if args.mode == MODE_DRY_RUN:
                simulation_warnings.append({"account": account["id"], "unavailable_reasons": reasons})
        used_accounts.append(account["id"])
        image_decision = draft.get("image_decision", {})
        with_image = image_decision.get("should_attach") is True and not args.without_image
        attempt_id = uuid4().hex
        base_record = build_record(
            draft, batch_date, args.mode, account, with_image, attempt_id, started_at,
            full_auto=full_auto,
        )
        phase = "created"

        def persist_phase(next_phase):
            nonlocal phase
            phase = next_phase
            if args.mode == MODE_DRY_RUN:
                return
            status = {
                "sending": "sending",
                "before_submit": "submitting",
                "after_submit": "submitted_unverified",
            }[next_phase]
            attempted = next_phase == "after_submit"
            phase_time = datetime.now()
            event = {
                **base_record,
                "date": phase_time.date().isoformat(),
                "timestamp": phase_time.isoformat(),
                "status": status,
                "external_posted": False,
                "submission_attempted": attempted,
            }
            append_jsonl(ROOT / "state/sent_log.jsonl", event)
            records.append(event)
            draft["assigned_account_id"] = account["id"]
            draft["external_posted"] = False
            draft["status"] = status
            draft["last_send_result"] = {
                "attempt_id": attempt_id,
                "account_id": account["id"],
                "status": status,
                "external_posted": False,
                "submission_attempted": attempted,
                "timestamp": event["timestamp"],
            }
            save_json(drafts_path, data)

        if args.mode != MODE_DRY_RUN:
            persist_phase("sending")
        adapter_draft = dict(draft, status="approved") if args.mode != MODE_DRY_RUN else draft
        try:
            result = adapter.process(
                adapter_draft,
                account=account,
                strategy=strategy,
                confirm=args.confirm,
                with_image=with_image,
                on_phase=persist_phase,
            )
        except AccountAuthError as exc:
            result = {
                "draft_id": draft["id"], "status": exc.code,
                "external_posted": False, "submission_attempted": False,
                "error": str(exc), "error_type": type(exc).__name__,
            }
        except Exception as exc:
            uncertain = phase in {"before_submit", "after_submit"}
            result = {
                "draft_id": draft["id"],
                "status": "submission_unknown" if uncertain else "send_failed",
                "external_posted": False,
                "submission_attempted": uncertain,
                "error": str(exc),
                "error_type": type(exc).__name__,
            }

        finished_at = datetime.now()
        record = {
            **base_record,
            "date": finished_at.date().isoformat(),
            "timestamp": finished_at.isoformat(),
            **result,
        }
        results.append(record)
        confirmed = is_confirmed(record)
        draft["external_posted"] = confirmed
        if args.mode != MODE_DRY_RUN:
            draft["assigned_account_id"] = account["id"]
            draft["last_send_result"] = {
                "attempt_id": attempt_id,
                "account_id": account["id"],
                "status": result["status"],
                "external_posted": confirmed,
                "submission_attempted": record.get("submission_attempted") is True,
                "timestamp": record["timestamp"],
            }
        if confirmed:
            draft["status"] = "posted"
        elif result["status"] in DRAFT_PASSTHROUGH_STATUSES | AUTH_FAILURE_STATUSES:
            draft["status"] = result["status"]
        elif result["status"] == "risk_blocked":
            draft["status"] = "blocked"
        log_name = "sent_log.jsonl" if args.mode != MODE_DRY_RUN else "run_log.jsonl"
        append_jsonl(ROOT / "state" / log_name, record)
        if args.mode != MODE_DRY_RUN:
            records.append(record)
        save_json(drafts_path, data)
        if result["status"] == "risk_blocked" and args.mode == MODE_BROWSER:
            mark_account_risk(account["id"])
            break
        if result["status"] in AUTH_FAILURE_STATUSES and args.mode == MODE_BROWSER:
            mark_account_auth_issue(account["id"], result["status"])
            break
        if result["status"] in FAILURE_STATUSES:
            break

    save_json(drafts_path, data)
    refresh_report(batch_date, {item.get("date") for item in results} if args.mode != MODE_DRY_RUN else ())
    summary = {
        "processed": len(results),
        "accounts": used_accounts,
        "account_pool": pool_status,
        "mode": args.mode,
        "full_auto": full_auto_summary,
        "external_posted": sum(item.get("external_posted") is True for item in results),
        "submitted_unverified": sum(item["status"] == "submitted_unverified" for item in results),
        "submission_unknown": sum(item["status"] == "submission_unknown" for item in results),
        "simulation_warnings": simulation_warnings,
        "blocked": blocked,
        "statuses": [item["status"] for item in results],
    }
    print(json.dumps(summary, ensure_ascii=False))
    return summary


def send_exit_code(summary):
    if not summary:
        return 5
    if summary.get("submission_unknown") or "submission_unknown" in summary.get("statuses", []):
        return 4
    failure_statuses = {"send_failed", "risk_blocked", "filled_not_posted"} | AUTH_FAILURE_STATUSES
    if summary.get("blocked") or any(status in failure_statuses for status in summary.get("statuses", [])):
        return 3
    return 0


def main():
    parser = argparse.ArgumentParser(description="人工审稿后处理评论；auto 按最久未使用原则轮换账号，浏览器默认由人最终点击")
    parser.add_argument("--drafts", required=True)
    parser.add_argument("--account", default="auto", help="账号 ID；默认 auto 自动选择可用账号")
    parser.add_argument("--mode", default="dry_run", choices=["dry_run", "manual", "browser"])
    parser.add_argument("--limit", type=int, default=1, help="单次默认只处理 1 条，避免批量外发")
    parser.add_argument("--confirm", action="store_true", help="真实浏览器发送的显式确认")
    parser.add_argument("--full-auto", action="store_true", help="显式启用已配置的全自动模式；不会放开额度")
    parser.add_argument("--auto-submit", action="store_true", help="单条显式授权：填入后由脚本点击发送按钮（须与 --confirm 同用）")
    parser.add_argument("--draft-id", help="只处理指定草稿 ID")
    parser.add_argument("--without-image", action="store_true", help="人工覆盖自动配图决策，本次只发文字")
    args = parser.parse_args()
    if args.limit <= 0:
        parser.error("--limit 必须是正整数；不处理草稿时请直接省略发送命令")
    if args.full_auto and args.mode != "browser":
        parser.error("--full-auto 仅支持 --mode browser")
    if args.full_auto and not args.confirm:
        parser.error("--full-auto 必须同时提供 --confirm")
    with file_lock(ROOT / "state/send.lock"):
        try:
            summary = process_sends(args)
        except PermissionError as exc:
            raise SystemExit(str(exc)) from exc
    exit_code = send_exit_code(summary)
    if exit_code:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
