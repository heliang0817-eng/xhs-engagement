import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from accounts import find_account, load_accounts
from lib.state import append_jsonl, load_json, save_json
from send_adapter import get_adapter

ROOT = Path(__file__).resolve().parents[1]


def load_sent_records():
    path = ROOT / "state/sent_log.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def precheck(account, strategy, records, now, requested):
    reasons = []
    run_date = now.date().isoformat()
    actual_today = [r for r in records if r.get("date") == run_date and r.get("external_posted") is True]
    if not account.get("enabled", False):
        reasons.append("account_disabled")
    if account.get("health") == "restricted":
        reasons.append("account_restricted")
    cooldown = account.get("cooldown_until")
    if cooldown and cooldown >= run_date:
        reasons.append("account_in_cooldown")
    global_limit = int(strategy.get("daily_external_post_limit", 0))
    if len(actual_today) + requested > global_limit:
        reasons.append("global_daily_limit")
    account_today = [r for r in actual_today if r.get("account_id") == account.get("id")]
    if len(account_today) + requested > int(account.get("daily_limit", 0)):
        reasons.append("account_daily_limit")
    account_records = [r for r in records if r.get("account_id") == account.get("id") and r.get("external_posted") is True]
    if account_records:
        last = max(datetime.fromisoformat(r["timestamp"]) for r in account_records)
        interval = timedelta(minutes=int(strategy.get("minimum_interval_minutes", 30)))
        if now - last < interval:
            reasons.append("minimum_interval_not_met")
    return reasons


def mark_account_risk(account_id):
    path = ROOT / "config/accounts.local.json"
    data = load_accounts()
    for account in data.get("accounts", []):
        if account["id"] == account_id:
            account["enabled"] = False
            account["health"] = "restricted"
            account["cooldown_until"] = (date.today() + timedelta(days=7)).isoformat()
    save_json(path, data)


def main():
    parser = argparse.ArgumentParser(description="人工审稿后，按指定账号处理评论；默认 dry-run")
    parser.add_argument("--drafts", required=True)
    parser.add_argument("--account", required=True)
    parser.add_argument("--mode", default="dry_run", choices=["dry_run", "manual", "browser"])
    parser.add_argument("--limit", type=int, default=1, help="单次默认只处理 1 条，避免批量外发")
    parser.add_argument("--confirm", action="store_true", help="真实浏览器发送的显式确认")
    parser.add_argument("--with-image", action="store_true")
    args = parser.parse_args()

    drafts_path = ROOT / args.drafts
    data = load_json(drafts_path, {})
    approved = [item for item in data.get("drafts", []) if item.get("status") == "approved"][: max(1, args.limit)]
    if not approved:
        print(json.dumps({"processed": 0, "reason": "no_approved_drafts"}, ensure_ascii=False))
        return

    strategy = load_json(ROOT / "config/strategy.json", {})
    account = find_account(args.account)
    now = datetime.now()
    if args.mode == "browser":
        if account is None:
            raise SystemExit("真实发送账号不存在；先运行 accounts.py add/enable")
        reasons = precheck(account, strategy, load_sent_records(), now, len(approved))
        if reasons:
            print(json.dumps({"processed": 0, "blocked": reasons}, ensure_ascii=False))
            return
    elif account is None:
        account = {"id": args.account, "label": "dry-run 演示账号", "enabled": False, "daily_limit": 0}

    adapter = get_adapter(args.mode)
    results = []
    for draft in approved:
        result = adapter.process(
            draft,
            account=account,
            strategy=strategy,
            confirm=args.confirm,
            with_image=args.with_image,
        )
        variant = draft["variants"][draft.get("selected_variant", 0)]
        record = {
            "date": now.date().isoformat(),
            "timestamp": now.isoformat(),
            "account_id": args.account,
            "draft_id": draft["id"],
            "post_id": draft["post_id"],
            "post_url": draft["post_url"],
            "comment": variant["text"],
            **result,
        }
        results.append(record)
        draft["last_send_result"] = {"account_id": args.account, "status": result["status"], "external_posted": result["external_posted"]}
        if result["external_posted"]:
            draft["status"] = "posted"
        log_name = "sent_log.jsonl" if args.mode != "dry_run" else "run_log.jsonl"
        append_jsonl(ROOT / "state" / log_name, record)
        if result["status"] == "risk_blocked" and args.mode == "browser":
            mark_account_risk(args.account)
            break
    save_json(drafts_path, data)
    print(json.dumps({
        "processed": len(results),
        "account": args.account,
        "mode": args.mode,
        "external_posted": sum(item["external_posted"] for item in results),
        "statuses": [item["status"] for item in results],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
