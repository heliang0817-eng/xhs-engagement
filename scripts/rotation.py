from datetime import datetime, timedelta

from accounts import load_accounts
from send_state import attempts_on, last_attempt_at


def precheck(account, strategy, records, now, requested=1):
    reasons = []
    run_date = now.date().isoformat()
    actual_today = attempts_on(records, run_date)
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
    last = last_attempt_at(records, account.get("id"))
    if last:
        interval = timedelta(minutes=int(strategy.get("minimum_interval_minutes", 30)))
        if now - datetime.fromisoformat(last) < interval:
            reasons.append("minimum_interval_not_met")
    return reasons


def account_configuration_issues(account, accounts):
    issues = []
    peers = [item for item in accounts if isinstance(item, dict) and item.get("id") != account.get("id")]
    for field, reason in (("storage_state", "duplicate_storage_state"), ("xhs_author_id", "duplicate_xhs_author_id")):
        value = account.get(field)
        if value and any(item.get(field) == value for item in peers):
            issues.append(reason)
    return issues


def _account_reasons(account, accounts, strategy, records, now, enforce):
    """Configuration issues plus (optionally) runtime eligibility reasons."""
    reasons = account_configuration_issues(account, accounts)
    if enforce:
        reasons += precheck(account, strategy, records, now, 1)
    return reasons


def eligible_accounts(accounts, strategy, records, now, enforce=True):
    """Accounts passing both configuration and runtime eligibility checks."""
    return [
        account for account in accounts
        if not _account_reasons(account, accounts, strategy, records, now, enforce)
    ]


def select_account(account_id, strategy, records, now, accounts_data=None, enforce=True):
    data = accounts_data if accounts_data is not None else load_accounts()
    accounts = data.get("accounts", [])
    if account_id != "auto":
        account = next((item for item in accounts if item.get("id") == account_id), None)
        if account is None:
            return None, ["account_not_found"]
        reasons = _account_reasons(account, accounts, strategy, records, now, enforce)
        return (account, []) if not reasons else (None, reasons)

    candidates = eligible_accounts(accounts, strategy, records, now, enforce)
    candidates.sort(key=lambda item: (last_attempt_at(records, item.get("id")) or "", item.get("id", "")))
    if not candidates:
        return None, ["no_available_account"]
    return candidates[0], []


def account_pool_status(accounts_data, strategy, records, now, enforce=True):
    accounts = [item for item in accounts_data.get("accounts", []) if isinstance(item, dict)]
    enabled = [item for item in accounts if item.get("enabled", False)]
    configuration_warnings = {
        item.get("id"): issues for item in accounts
        if (issues := account_configuration_issues(item, accounts))
    }
    eligible = eligible_accounts(accounts, strategy, records, now, enforce)
    if len(eligible) >= 2:
        mode = "rotation"
        warning = None
    elif len(eligible) == 1:
        mode = "single_account"
        warning = "single_account_no_rotation"
    else:
        mode = "no_available_account"
        warning = "no_eligible_account"
    valid_enabled = [item for item in enabled if not account_configuration_issues(item, accounts)]
    return {
        "configured_accounts": len(accounts),
        "enabled_accounts": len(enabled),
        "eligible_accounts": [item.get("id") for item in eligible],
        "rotation_configured": len(valid_enabled) >= 2,
        "rotation_available": len(eligible) >= 2,
        "mode": mode,
        "warning": warning,
        "configuration_warnings": configuration_warnings,
    }
