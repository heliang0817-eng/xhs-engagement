import argparse
import json
from datetime import date, datetime
from pathlib import Path

from lib.state import load_json, save_json
from send_state import attempts_on

ROOT = Path(__file__).resolve().parents[1]
LOCAL_CONFIG = ROOT / "config/accounts.local.json"
EXAMPLE_CONFIG = ROOT / "config/accounts.example.json"


def load_accounts():
    return load_json(LOCAL_CONFIG, {"mode": "human_review_then_manual_click", "accounts": []})


def find_account(account_id):
    for account in load_accounts().get("accounts", []):
        if account["id"] == account_id:
            return account
    return None


def sent_today(account_id, run_date):
    path = ROOT / "state/sent_log.jsonl"
    if not path.exists():
        return []
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in records if r.get("account_id") == account_id and r.get("date") == run_date and r.get("external_posted") is True]


def attempts_today(account_id, run_date):
    path = ROOT / "state/sent_log.jsonl"
    if not path.exists():
        return []
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in attempts_on(records, run_date) if r.get("account_id") == account_id]


def remaining_quota(account_id, run_date=None):
    account = find_account(account_id)
    if not account:
        return 0
    run_date = run_date or date.today().isoformat()
    return max(0, int(account.get("daily_limit", 0)) - len(attempts_today(account_id, run_date)))


def masked(account, run_date):
    return {
        "id": account["id"],
        "label": account.get("label", ""),
        "enabled": account.get("enabled", False),
        "health": account.get("health", "unknown"),
        "identity_configured": bool(account.get("xhs_author_id")),
        "daily_limit": account.get("daily_limit", 0),
        "sent_today": len(sent_today(account["id"], run_date)),
        "attempts_today": len(attempts_today(account["id"], run_date)),
        "pending_confirmation": max(0, len(attempts_today(account["id"], run_date)) - len(sent_today(account["id"], run_date))),
        "remaining": remaining_quota(account["id"], run_date),
        "cooldown_until": account.get("cooldown_until"),
        "login_state_configured": bool(account.get("storage_state")),
    }


def main():
    parser = argparse.ArgumentParser(description="本地账号池管理；配置保存在被 Git 忽略的 accounts.local.json")
    parser.add_argument("action", choices=["init", "list", "status", "add", "enable", "disable"])
    parser.add_argument("--id")
    parser.add_argument("--label", default="")
    parser.add_argument("--daily-limit", type=int, default=1)
    parser.add_argument("--date", default=date.today().isoformat())
    args = parser.parse_args()

    if args.action == "init":
        if LOCAL_CONFIG.exists():
            raise SystemExit("本地配置已存在，未覆盖")
        save_json(LOCAL_CONFIG, load_json(EXAMPLE_CONFIG, {"accounts": []}))
        print(f"已创建 {LOCAL_CONFIG.relative_to(ROOT)}；请修改账号信息，不要提交到 Git")
        return

    data = load_accounts()
    if args.action == "list":
        accounts = [masked(item, args.date) for item in data.get("accounts", [])]
        print(json.dumps(accounts, ensure_ascii=False, indent=2))
        return
    if args.action == "status":
        from rotation import account_pool_status
        from send_state import load_sent_records
        strategy = load_json(ROOT / "config/strategy.json", {})
        now = datetime.fromisoformat(f"{args.date}T23:59:59")
        result = account_pool_status(data, strategy, load_sent_records(ROOT), now)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    if not args.id:
        raise SystemExit("该操作需要 --id")
    matches = [item for item in data.setdefault("accounts", []) if item["id"] == args.id]

    if args.action == "add":
        if matches:
            raise SystemExit("账号 ID 已存在")
        data["accounts"].append({
            "id": args.id,
            "label": args.label,
            "enabled": False,
            "daily_limit": args.daily_limit,
            "health": "unknown",
            "xhs_author_id": "",
            "cooldown_until": None,
            "storage_state": f"secrets/xhs/{args.id}.json",
        })
    else:
        if len(matches) != 1:
            raise SystemExit("账号不存在，请先 add")
        matches[0]["enabled"] = args.action == "enable"
    save_json(LOCAL_CONFIG, data)
    print(json.dumps(masked(find_account(args.id), args.date), ensure_ascii=False))


if __name__ == "__main__":
    main()
