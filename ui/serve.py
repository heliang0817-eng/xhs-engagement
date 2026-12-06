#!/usr/bin/env python3
"""本地 UI 原型服务；仅开放白名单配置字段的受控编辑，不启动采集、模型或发送任务。"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from functools import partial
from urllib.parse import parse_qs, urljoin, urlsplit
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))

from comment_generator import resolve_comments
from discover import discover, split_review_items
from draft import make_drafts
from image_decision import attach_demo_images, load_demo_asset_library
from lib.config import load_product_config
from lib.state import load_json, save_json
from semantic import resolve_semantic


def demo_payload():
    posts = load_json(ROOT / "data/sample_posts.json", [])
    # 演示数据固定筛选行为，不随全局配置漂移（真实批次用 config 原值）
    keywords = {
        **load_json(ROOT / "config/keywords.json", {}),
        "same_author_batch_limit": 1,
        "daily_review_limit": 8,
    }
    strategy = load_json(ROOT / "config/strategy.json", {})
    product = load_product_config(ROOT)
    content = load_json(ROOT / "config/content_strategy.json", {})
    semantic, semantic_metadata = resolve_semantic(posts, "file", "data/semantic_results.sample.json")
    selected, rejected = discover(posts, keywords, set(), date(2026, 12, 4), semantic_by_id=semantic, limit=8)
    review_queue, rejected = split_review_items(rejected)
    generated, content_metadata = resolve_comments(
        selected, product, strategy, content, "file", "data/comment_results.sample.json", ROOT,
    )
    with tempfile.TemporaryDirectory() as temp:
        drafts = make_drafts({"selected": selected}, strategy, product, temp, "2026-12-04", content, generated)
    attach_demo_images(drafts, load_demo_asset_library(ROOT), ROOT)
    return {
        "date": "2026-12-04", "synthetic": True, "selected": selected,
        "review_queue": review_queue, "rejected": rejected, "drafts": drafts,
        "semantic_metadata": semantic_metadata, "content_metadata": content_metadata,
        "daily_external_post_limit": strategy.get("daily_external_post_limit", 0),
    }


REPORT_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}-(?:report|review)\.md$")


def run_payload():
    """Latest real local batch from out/, mirroring the demo payload structure."""
    out_dir = ROOT / "out"
    for path in sorted(out_dir.glob("*-drafts.json"), reverse=True):
        run_date = path.name[:10]
        drafts_data = load_json(path, {})
        drafts = [item for item in drafts_data.get("drafts", []) if isinstance(item, dict)]
        if not drafts:
            continue
        discovered = load_json(out_dir / f"{run_date}-discovered.json", {})
        strategy = load_json(ROOT / "config/strategy.json", {})
        collection = discovered.get("collection_metadata") or {}
        return {
            "date": run_date,
            "synthetic": False,
            "source": "collected" if collection else "imported",
            "selected": discovered.get("selected", []),
            "review_queue": discovered.get("review_queue", []),
            "rejected": discovered.get("rejected", []),
            "drafts": drafts,
            "semantic_metadata": discovered.get("semantic_metadata", {}),
            "content_metadata": drafts_data.get("content_metadata", {}),
            "collection_metadata": collection,
            "media_applied_count": discovered.get("media_applied_count", 0),
            "daily_external_post_limit": strategy.get("daily_external_post_limit", 0),
        }
    raise FileNotFoundError("no_local_batch")


def read_jsonl(path, limit=None):
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    if limit:
        lines = lines[-limit:]
    values = []
    for line in lines:
        try:
            values.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return values


def ops_payload():
    """Read-only view of local job history, reports and schedule status."""
    reports = []
    out_dir = ROOT / "out"
    if out_dir.exists():
        for path in sorted(out_dir.glob("*-*.md")):
            if not REPORT_NAME.match(path.name):
                continue
            reports.append({
                "name": path.name,
                "kind": "report" if path.name.endswith("-report.md") else "review",
                "date": path.name[:10],
                "size": path.stat().st_size,
                "url": "/reports/" + path.name,
            })
    reports.sort(key=lambda item: (item["date"], item["name"]), reverse=True)
    schedule_path = Path.home() / "Library/LaunchAgents" / "com.tappreading.xhs.daily.plist"
    return {
        "read_only": True,
        "last": load_json(ROOT / "state/daily_job_last.json", {}),
        "runs": list(reversed(read_jsonl(ROOT / "state/daily_job_runs.jsonl", 12))),
        "run_dates": load_json(ROOT / "state/run_dates.json", []),
        "reports": reports,
        "schedule": {
            "label": "com.tappreading.xhs.daily",
            "installed": schedule_path.exists(),
            "path": str(schedule_path),
        },
        "commands": [
            {"label": "运行合成演示批次", "command": "python3 scripts/daily_job.py --sample"},
            {"label": "运行真实采集批次", "command": "python3 scripts/daily_job.py --collect-account main"},
            {"label": "预览本机定时配置", "command": "python3 scripts/schedule_local.py preview"},
            {"label": "查看全自动开关", "command": "python3 scripts/automation.py status"},
        ],
    }


ACCOUNT_ID_PATTERN = re.compile(r"[a-z][a-z0-9_-]{1,23}")


def _save_accounts(data):
    """Backup then atomically persist accounts.local.json."""
    path = ROOT / "config/accounts.local.json"
    original = path.read_text(encoding="utf-8") if path.exists() else "{}"
    backup_base = _backup_path()
    backup = backup_base.with_name(f"accounts.{backup_base.name}.json")
    backup.write_text(original, encoding="utf-8")
    _atomic_write_json(path, data)
    return str(backup.relative_to(ROOT))


def _find_account(accounts, account_id):
    account = next((item for item in accounts if item.get("id") == account_id), None)
    if not account:
        raise ValueError("账号不存在")
    return account


def accounts_mutate(payload):
    """UI-managed account pool changes; login state still requires personal QR scan."""
    from accounts import load_accounts
    from rotation import account_configuration_issues

    action = payload.get("action")
    data = load_accounts()
    accounts = data.setdefault("accounts", [])
    message = ""

    if action == "add":
        account_id = payload.get("id")
        if not isinstance(account_id, str) or not ACCOUNT_ID_PATTERN.fullmatch(account_id):
            raise ValueError("账号 ID 必须是 2~24 位小写字母开头的小写字母/数字/-/_ 组合（如 secondary）")
        if any(item.get("id") == account_id for item in accounts):
            raise ValueError(f"账号 {account_id} 已存在")
        daily_limit = payload.get("daily_limit", 5)
        if isinstance(daily_limit, bool) or not isinstance(daily_limit, int) or not 1 <= daily_limit <= 20:
            raise ValueError("单账号日额度必须是 1～20 的整数")
        author_id = payload.get("xhs_author_id") or ""
        if author_id and not re.fullmatch(r"[0-9a-zA-Z_-]{8,64}", author_id):
            raise ValueError("作者 ID 格式不正确；留空可登录后用「探测身份」自动登记")
        author_id = author_id or None
        accounts.append({
            "id": account_id, "enabled": False, "health": "pending_login",
            "daily_limit": daily_limit, "storage_state": f"secrets/xhs/{account_id}.json",
            "xhs_author_id": author_id,
        })
        message = (
            f"账号 {account_id} 已创建（未启用）。下一步：在终端运行 "
            f"`python3 scripts/xhs_auth.py --account {account_id}` 扫码登录；"
            "登录成功后回本页点「探测身份」登记作者 ID，再点「启用」"
        )

    elif action == "update":
        account_id = payload.get("id")
        account = _find_account(accounts, account_id)
        if "daily_limit" in payload:
            limit = payload["daily_limit"]
            if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 20:
                raise ValueError("单账号日额度必须是 0～20 的整数")
            account["daily_limit"] = limit
        if "enabled" in payload:
            enabled = payload["enabled"]
            if not isinstance(enabled, bool):
                raise ValueError("enabled 必须是布尔值")
            if enabled:
                state_path = ROOT / account.get("storage_state", "")
                if not state_path.is_file():
                    raise ValueError("登录态文件不存在；先在终端完成扫码登录，再启用")
                if not account.get("xhs_author_id"):
                    raise ValueError("尚未登记作者 ID；先点「探测身份」自动登记")
                if account.get("health") == "pending_login":
                    account["health"] = "ok"
            account["enabled"] = enabled
        if "cooldown_until" in payload:
            value = payload["cooldown_until"]
            if value is not None and (not isinstance(value, str) or not BATCH_DATE.match(value)):
                raise ValueError("冷却截止日必须是 YYYY-MM-DD 或 null")
            account["cooldown_until"] = value
        message = f"账号 {account_id} 已更新"

    elif action == "detect_identity":
        account_id = payload.get("id")
        account = _find_account(accounts, account_id)
        state_path = ROOT / account.get("storage_state", "")
        if not state_path.is_file():
            raise ValueError("登录态文件不存在；先在终端完成扫码登录")
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise RuntimeError("可选依赖缺失：pip install playwright && playwright install chromium")
        browser_config = load_json(ROOT / "config/strategy.json", {}).get("browser", {})
        selector = browser_config.get("selectors", {}).get("current_account_profile")
        if not selector:
            raise RuntimeError("主页入口选择器尚未校准")
        detected = None
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(storage_state=str(state_path), viewport={"width": 1280, "height": 800})
                page = context.new_page()
                page.goto(browser_config.get("auth_check_url", "https://www.xiaohongshu.com"), wait_until="domcontentloaded")
                page.wait_for_timeout(3000)
                body = page.content()
                if any(word in body for word in browser_config.get("auth_words", [])):
                    raise RuntimeError("登录态已失效；请重新扫码登录")
                from xhs_auth import author_id_from_url
                href = page.locator(selector).first.get_attribute("href")
                detected = author_id_from_url(urljoin(browser_config.get("auth_check_url", "https://www.xiaohongshu.com"), href or ""))
                context.close()
            finally:
                browser.close()
        if not detected:
            raise RuntimeError("未能在首页找到当前账号主页链接；确认登录的是该账号后重试")
        if any(item.get("xhs_author_id") == detected and item.get("id") != account_id for item in accounts):
            raise RuntimeError("探测到的作者 ID 与已有账号重复（同一身份不能登记为多个账号）")
        account["xhs_author_id"] = detected
        if account.get("health") == "pending_login":
            account["health"] = "ok"
        message = f"已登记作者 ID（{detected[:4]}…{detected[-4:]}）；现在可以「启用」该账号"

    elif action == "remove":
        account_id = payload.get("id")
        account = _find_account(accounts, account_id)
        from send_state import load_sent_records
        used = any(record.get("account_id") == account_id for record in load_sent_records(ROOT))
        if used:
            raise ValueError("该账号已有发送记录，不可删除；可停用（enabled=false）保留审计历史")
        accounts[:] = [item for item in accounts if item.get("id") != account_id]
        message = f"账号 {account_id} 已删除"

    else:
        raise ValueError("不支持的账号操作")

    for item in accounts:
        issues = account_configuration_issues(item, accounts)
        if issues:
            raise ValueError(f"配置冲突：{item.get('id')} → {'; '.join(issues)}（登录态或作者 ID 与其他账号重复）")

    backup = _save_accounts(data)
    return {"ok": True, "action": action, "message": message, "backup": backup}


def accounts_payload():
    """Read-only, masked account pool and send state; never returns cookies or author IDs."""
    from accounts import load_accounts, masked
    from automation import load_automation
    from rotation import account_pool_status
    from send_state import load_sent_records

    run_date = date.today().isoformat()
    data = load_accounts()
    strategy = load_json(ROOT / "config/strategy.json", {})
    records = load_sent_records(ROOT)
    pool = account_pool_status(data, strategy, records, datetime.now())
    automation = load_automation(ROOT)
    accounts = [masked(item, run_date) for item in data.get("accounts", [])]
    recent = []
    for record in records[-12:]:
        recent.append({
            "timestamp": record.get("timestamp", ""),
            "account_id": record.get("account_id", ""),
            "draft_id": record.get("draft_id", ""),
            "post_title": record.get("post_title", ""),
            "status": record.get("status", ""),
            "mode": record.get("mode", ""),
            "external_posted": bool(record.get("external_posted")),
            "submission_attempted": bool(
                record.get("submission_attempted") or record.get("prior_submission_attempted")
            ),
        })
    return {
        "read_only": True,
        "date": run_date,
        "accounts": accounts,
        "pool": pool,
        "automation": {
            "enabled": automation.get("enabled") is True,
            "auto_submit": automation.get("auto_submit") is True,
            "configured": bool(automation.get("configured")),
        },
        "strategy": {
            "daily_external_post_limit": strategy.get("daily_external_post_limit", 0),
            "minimum_interval_minutes": strategy.get("minimum_interval_minutes", 30),
            "browser_auto_submit": strategy.get("browser", {}).get("auto_submit", False),
        },
        "send_records": list(reversed(recent)),
        "summary": {
            "accounts": len(accounts),
            "eligible": len(pool.get("eligible_accounts", [])),
            "attempts_today": sum(item["attempts_today"] for item in accounts),
            "pending_confirmation": sum(item["pending_confirmation"] for item in accounts),
            "external_today": sum(item["sent_today"] for item in accounts),
        },
        "commands": [
            {"label": "查看账号池资格", "command": "python3 scripts/accounts.py status"},
            {"label": "查看脱敏账号列表", "command": "python3 scripts/accounts.py list"},
            {"label": "试运行草稿发送（不外发）", "command": "python3 scripts/send_comments.py --drafts out/2026-12-04-drafts.json --mode dry_run --limit 1"},
            {"label": "查看全自动开关", "command": "python3 scripts/automation.py status"},
        ],
    }


EDITABLE_FIELDS = {
    "strategy.json": {
        "daily_external_post_limit": {"kind": "int", "min": 0, "max": 20, "label": "全局外发额度"},
        "minimum_interval_minutes": {"kind": "int", "min": 0, "max": 240, "label": "最短发送间隔(分钟)"},
    },
    "automation.local.json": {
        "daily_run_time": {"kind": "time", "label": "每日运转时间"},
    },
    "discovery.json": {
        "queries": {"kind": "string_list", "min": 1, "max": 20, "max_item_chars": 80, "label": "检索词"},
    },
    "keywords.json": {
        "window_days": {"kind": "int", "min": 1, "max": 365, "label": "时间窗口"},
        "daily_review_limit": {"kind": "int", "min": 1, "max": 100, "label": "每日复核上限"},
        "help_terms": {"kind": "string_list", "min": 1, "max": 100, "max_item_chars": 40, "label": "求助意图词"},
        "explicit_help_terms": {"kind": "string_list", "min": 1, "max": 100, "max_item_chars": 40, "label": "显式求助词"},
        "commercial_exclude_terms": {"kind": "string_list", "min": 1, "max": 100, "max_item_chars": 40, "label": "强商业排除词"},
        "weak_commercial_terms": {"kind": "string_list", "min": 0, "max": 100, "max_item_chars": 40, "label": "弱商业信号词"},
        "commercial_context_terms": {"kind": "string_list", "min": 1, "max": 100, "max_item_chars": 40, "label": "交易语境词"},
    },
    "content_strategy.json": {
        "minimum_comment_chars": {"kind": "int", "min": 10, "max": 100, "label": "评论字数下限"},
        "maximum_comment_chars": {"kind": "int", "min": 20, "max": 300, "label": "评论字数上限"},
        "maximum_variant_similarity": {"kind": "float", "min": 0, "max": 1, "label": "版本相似度上限"},
    },
}
EDITABLE_BY_LABEL = {
    rule["label"]: (file_name, field, rule)
    for file_name, fields in EDITABLE_FIELDS.items()
    for field, rule in fields.items()
}
CONFIG_EXAMPLES = {"automation.local.json": "automation.example.json"}
AUTO_SEND_CONFIRM_TEXT = "开启自动发送"


def load_config_or_example(file_name):
    path = ROOT / "config" / file_name
    if path.exists():
        return load_json(path, {})
    example = CONFIG_EXAMPLES.get(file_name)
    return load_json(ROOT / "config" / example, {}) if example else {}


def validate_edit_value(value, rule):
    kind = rule["kind"]
    if kind == "time":
        if not isinstance(value, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value.strip()):
            raise ValueError(f"{rule['label']} 必须是 HH:MM 格式（例如 09:30）")
        return value.strip()
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{rule['label']} 必须是整数")
        if not rule["min"] <= value <= rule["max"]:
            raise ValueError(f"{rule['label']} 必须在 {rule['min']}～{rule['max']} 之间")
        return value
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{rule['label']} 必须是数字")
        value = float(value)
        if not rule["min"] <= value <= rule["max"]:
            raise ValueError(f"{rule['label']} 必须在 {rule['min']}～{rule['max']} 之间")
        return value
    if kind == "string_list":
        if not isinstance(value, list):
            raise ValueError(f"{rule['label']} 必须是列表")
        if not rule["min"] <= len(value) <= rule["max"]:
            raise ValueError(f"{rule['label']} 条目数必须在 {rule['min']}～{rule['max']} 之间")
        cleaned = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError(f"{rule['label']} 每一项必须是文字")
            item = item.strip()
            if not item or len(item) > rule["max_item_chars"]:
                raise ValueError(f"{rule['label']} 每项需为 1～{rule['max_item_chars']} 字")
            if item not in cleaned:
                cleaned.append(item)
        return cleaned
    raise ValueError(f"未知字段类型: {kind}")


def _commit_config_writes(writes):
    """Back up existing files, atomically write new contents, run tests, roll back on failure."""
    backups = []
    originals = {}
    created = []
    try:
        for file_name, data in writes.items():
            path = ROOT / "config" / file_name
            if path.exists():
                original = path.read_text(encoding="utf-8")
                originals[file_name] = original
            else:
                created.append(file_name)
            backup_dir = ROOT / ".settings-backups"
            backup_dir.mkdir(exist_ok=True)
            if path.exists():
                backup = backup_dir / f"{file_name}.{_backup_path().name}.json"
                backup.write_text(original, encoding="utf-8")
                backups.append(str(backup.relative_to(ROOT)))
            _atomic_write_json(path, data)
        test_process = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
            cwd=ROOT, capture_output=True, text=True, timeout=180,
        )
        if test_process.returncode != 0:
            raise RuntimeError("保存后测试失败，已自动回滚：" + (test_process.stderr or test_process.stdout)[-1200:])
        return {
            "ok": True,
            "changed_files": list(writes),
            "backups": backups,
            "test_summary": (test_process.stderr or test_process.stdout).strip().splitlines()[-3:],
            "restart_required": True,
            "message": "配置已保存并通过测试；重启 UI 服务后生效。",
        }
    except Exception:
        for file_name, original in originals.items():
            (ROOT / "config" / file_name).write_text(original, encoding="utf-8")
        for file_name in created:
            (ROOT / "config" / file_name).unlink(missing_ok=True)
        raise


def set_auto_send(enable, confirm_text=None):
    """Turn the daily auto-send toggle on or off in automation.local.json; defaults stay manual."""
    if enable and confirm_text != AUTO_SEND_CONFIRM_TEXT:
        raise ValueError(f"开启自动发送需要输入确认文字「{AUTO_SEND_CONFIRM_TEXT}」")
    file_name = "automation.local.json"
    data = load_config_or_example(file_name)
    data["enabled"] = bool(enable)
    data["auto_submit"] = bool(enable)
    result = _commit_config_writes({file_name: data})
    result["auto_send_enabled"] = bool(enable)
    result["message"] = (
        "自动发送已开启：每日将按设定时间自动审稿并发送通过全部校验的评论；请确认本机调度已安装。"
        if enable else "自动发送已关闭，恢复人工手动发送。"
    )
    return result


def save_settings_edits(patch):
    """Validate, back up, atomically write whitelisted fields, run tests, roll back on failure."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("提交内容为空")
    staged = {}
    for label, value in patch.items():
        if label not in EDITABLE_BY_LABEL:
            raise ValueError(f"字段不在可编辑白名单: {label}")
        file_name, field, rule = EDITABLE_BY_LABEL[label]
        staged.setdefault(file_name, {})[field] = validate_edit_value(value, rule)
    content = staged.get("content_strategy.json", {})
    if "minimum_comment_chars" in content or "maximum_comment_chars" in content:
        minimum = content.get("minimum_comment_chars", load_json(ROOT / "config/content_strategy.json", {}).get("minimum_comment_chars", 20))
        maximum = content.get("maximum_comment_chars", load_json(ROOT / "config/content_strategy.json", {}).get("maximum_comment_chars", 180))
        if minimum > maximum:
            raise ValueError("评论字数下限不能大于上限")
    writes = {}
    for file_name, fields in staged.items():
        data = load_config_or_example(file_name)
        data.update(fields)
        writes[file_name] = data
    result = _commit_config_writes(writes)
    result["changed_fields"] = [f"{file_name}:{field}" for file_name, fields in staged.items() for field in fields]
    return result


def settings_payload():
    """Read-only view of effective configuration; editing stays in versioned JSON files."""
    from accounts import load_accounts
    from automation import load_automation

    keywords = load_json(ROOT / "config/keywords.json", {})
    strategy = load_json(ROOT / "config/strategy.json", {})
    discovery = load_json(ROOT / "config/discovery.json", {})
    content = load_json(ROOT / "config/content_strategy.json", {})
    image = load_json(ROOT / "config/image_assets.json", {})
    demo = load_json(ROOT / "config/image_assets.demo.json", {})
    automation = load_automation(ROOT)
    accounts = load_accounts()
    browser = strategy.get("browser", {})
    schedule_installed = (Path.home() / "Library/LaunchAgents" / "com.tappreading.xhs.daily.plist").exists()
    auto_send_enabled = automation.get("enabled") is True and automation.get("auto_submit") is True
    payload = {
        "read_only": False,
        "auto_send_enabled": auto_send_enabled,
        "editable_note": "仅白名单字段可编辑；账号身份、登录态与素材发布权限保持只读，自动发送开关需显式确认。",
        "sections": [
            {
                "id": "safety", "title": "发送安全边界", "tone": "amber",
                "items": [
                    {"label": "全自动总开关", "value": "开启" if automation.get("enabled") else "关闭", "tone": "ok" if not automation.get("enabled") else "warn"},
                    {"label": "自动提交", "value": "开启" if automation.get("auto_submit") else "关闭", "tone": "ok" if not automation.get("auto_submit") else "warn"},
                    {"label": "全局外发额度", "value": f"{strategy.get('daily_external_post_limit', 0)} 条/日", "tone": "ok" if strategy.get("daily_external_post_limit", 0) == 0 else "neutral"},
                    {"label": "最短发送间隔(分钟)", "value": f"{strategy.get('minimum_interval_minutes', 0)} 分钟"},
                    {"label": "允许自动提交", "value": "是" if browser.get("auto_submit") else "否", "tone": "ok" if not browser.get("auto_submit") else "warn"},
                    {"label": "遇阻停止条件", "value": strategy.get("stop_on", []), "kind": "chips"},
                ],
                "note": "全局外发额度可在设置页调整（0 表示完全关闭外发）；自动发送的启停使用下方「每日自动发送」面板的显式按钮。",
            },
            {
                "id": "automation", "title": "每日自动发送", "tone": "amber",
                "items": [
                    {"label": "自动发送开关", "value": "开启" if auto_send_enabled else "关闭", "tone": "warn" if auto_send_enabled else "ok"},
                    {"label": "每日运转时间", "value": automation.get("daily_run_time", "09:00")},
                    {"label": "单次发送上限", "value": f"{automation.get('max_posts_per_run', 1)} 条/次"},
                    {"label": "发送模式", "value": "浏览器模式 · 通过全部校验后自动点击"},
                    {"label": "本机调度", "value": "已安装（launchd）" if schedule_installed else "未安装（安装需终端确认）", "tone": "ok" if schedule_installed else "neutral"},
                ],
                "note": "默认人工手动发送。开启后每日按设定时间自动审稿并自动发送通过全部校验的评论，仍受全局外发额度、账号健康与风控约束；修改运转时间后需在终端重新安装本机调度。",
            },
            {
                "id": "screening", "title": "筛选与优先级", "version": f"keywords v{keywords.get('version', '—')} · {keywords.get('scoring_version', '—')}",
                "items": [
                    {"label": "时间窗口", "value": f"{keywords.get('window_days', 0)} 天"},
                    {"label": "每日复核上限", "value": f"{keywords.get('daily_review_limit', 0)} 帖"},
                    {"label": "同作者批次上限", "value": f"{keywords.get('same_author_batch_limit', 0)} 帖"},
                    {"label": "历史去重窗口", "value": f"{keywords.get('history_days', 0)} 天"},
                    {"label": "目标年龄范围", "value": keywords.get("target_age_range", []), "kind": "chips"},
                    {"label": "年龄范围已核验", "value": "是" if keywords.get("target_age_range_verified") else "否", "tone": "warn" if not keywords.get("target_age_range_verified") else "ok"},
                    {"label": "支持的级别", "value": keywords.get("supported_book_levels", []) or ["未显式限定"], "kind": "chips"},
                    {"label": "阅读场景", "value": keywords.get("target_reading_scenes", []), "kind": "chips"},
                    {"label": "命中主题词", "value": keywords.get("required_terms", []) + keywords.get("required_word_terms", []), "kind": "chips"},
                    {"label": "求助意图词", "value": keywords.get("help_terms", []), "kind": "chips"},
                    {"label": "显式求助词", "value": keywords.get("explicit_help_terms", []), "kind": "chips"},
                    {"label": "强商业排除词", "value": keywords.get("commercial_exclude_terms", []), "kind": "chips"},
                    {"label": "弱商业信号词", "value": keywords.get("weak_commercial_terms", []), "kind": "chips"},
                    {"label": "交易语境词", "value": keywords.get("commercial_context_terms", []), "kind": "chips"},
                ],
            },
            {
                "id": "collection", "title": "采集设置", "version": discovery.get("version", "—"),
                "items": [
                    {"label": "检索词", "value": discovery.get("queries", []), "kind": "chips"},
                    {"label": "每词最大帖数", "value": discovery.get("max_notes_per_query", 0)},
                    {"label": "滚动轮数", "value": discovery.get("scroll_rounds", 0)},
                    {"label": "请求间隔", "value": f"{discovery.get('request_interval_seconds', 0)} 秒"},
                    {"label": "页面超时", "value": f"{discovery.get('page_timeout_ms', 0)} ms"},
                    {"label": "风控词", "value": discovery.get("risk_words", []), "kind": "chips"},
                ],
                "note": "采集只读、低频；遇到验证码或风控立即停止，不绕过、重试或自动登录。",
            },
            {
                "id": "content", "title": "评论生成", "version": content.get("prompt_version", "—"),
                "items": [
                    {"label": "评论字数下限", "value": content.get("minimum_comment_chars", 0)},
                    {"label": "评论字数上限", "value": content.get("maximum_comment_chars", 0)},
                    {"label": "版本相似度上限", "value": content.get("maximum_variant_similarity", 0)},
                    {"label": "默认口吻", "value": content.get("default_voice_profile", "—")},
                    {"label": "转化字段必填", "value": "是" if content.get("require_conversion_fields") else "否"},
                    {"label": "禁用词", "value": strategy.get("banned_terms", []), "kind": "chips"},
                    {"label": "AI 腔过滤器", "value": content.get("ai_tone_terms", []), "kind": "chips"},
                ],
            },
            {
                "id": "assets", "title": "素材与配图",
                "items": [
                    {"label": "真实素材数量", "value": f"{len(image.get('assets', []))} 张", "tone": "warn" if not image.get("assets") else "ok"},
                    {"label": "允许格式", "value": image.get("format_priority", []), "kind": "chips"},
                    {"label": "可配图卖点", "value": f"{len(image.get('visual_product_points', []))} 个"},
                    {"label": "演示素材数量", "value": f"{len(demo.get('assets', []))} 张"},
                    {"label": "演示素材可发布", "value": "是" if demo.get("publishable") else "否", "tone": "ok" if not demo.get("publishable") else "warn"},
                ],
                "note": demo.get("notice", ""),
            },
            {
                "id": "accounts", "title": "账号与轮换",
                "items": [
                    {"label": "账号模式", "value": accounts.get("mode", "—")},
                    {"label": "轮换策略", "value": accounts.get("rotation_policy", "—")},
                    {"label": "已配置账号", "value": f"{len(accounts.get('accounts', []))} 个"},
                ],
                "note": "账号身份与登录态只在本机保存；设置页不展示 Cookie、作者 ID 或 secrets/ 内容。",
            },
        ],
        "commands": [
            {"label": "查看筛选规则", "command": "cat config/keywords.json"},
            {"label": "查看发送策略", "command": "cat config/strategy.json"},
            {"label": "查看全自动开关", "command": "python3 scripts/automation.py status"},
            {"label": "查看账号资格", "command": "python3 scripts/accounts.py status"},
            {"label": "校验规则测试", "command": "python3 -m unittest discover -s tests"},
        ],
    }
    for section in payload["sections"]:
        for item in section["items"]:
            if item["label"] in EDITABLE_BY_LABEL:
                file_name, field, rule = EDITABLE_BY_LABEL[item["label"]]
                item.update({
                    "editable": True, "config_file": file_name, "config_field": field,
                    "edit_kind": rule["kind"], "min": rule.get("min"), "max": rule.get("max"),
                    "max_item_chars": rule.get("max_item_chars", 0),
                    "edit_value": load_config_or_example(file_name).get(field),
                })
    payload["editable_count"] = sum(
        1 for section in payload["sections"] for item in section["items"] if item.get("editable")
    )
    return payload


BATCH_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _load_batch_drafts(payload):
    """Validate batch date and draft id, then load the batch's drafts file."""
    run_date = payload.get("date") or ""
    if not BATCH_DATE.match(run_date):
        raise ValueError("批次日期格式不正确")
    draft_id = payload.get("draft_id")
    if not isinstance(draft_id, str) or not draft_id:
        raise ValueError("缺少草稿 ID")
    path = ROOT / "out" / f"{run_date}-drafts.json"
    if not path.is_file():
        raise FileNotFoundError("未找到该批次的草稿文件")
    return run_date, draft_id, path, load_json(path, {})


def _backup_path():
    backup_dir = ROOT / ".settings-backups"
    backup_dir.mkdir(exist_ok=True)
    return backup_dir / datetime.now().strftime("%Y%m%d-%H%M%S%f")


def _atomic_write_json(path, data):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        temp_path = Path(handle.name)
    os.replace(temp_path, path)


def apply_review_action(payload):
    """Apply a review action to the real local batch through the project's state machine."""
    from report import render_report
    from review_queue import approve_draft, edit_draft, find_draft, reject_draft, render_queue, select_variant

    if not isinstance(payload, dict):
        raise ValueError("请求体必须是 JSON 对象")
    run_date, draft_id, path, data = _load_batch_drafts(payload)
    action = payload.get("action")
    if action not in {"select_variant", "edit", "approve", "reject"}:
        raise ValueError("不支持的审稿操作")
    draft = find_draft(data, draft_id)
    variant_number = payload.get("variant")
    if variant_number is not None:
        if isinstance(variant_number, bool) or not isinstance(variant_number, int) or variant_number < 1:
            raise ValueError("评论版本编号无效")
        select_variant(data, draft_id, variant_number, "ui_review")
    if action == "select_variant":
        pass
    elif action == "edit":
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("评论内容不能为空")
        edit_draft(data, draft_id, text, payload.get("evidence"), "ui_review")
    elif action == "approve":
        approve_draft(data, draft_id)
    elif action == "reject":
        reject_draft(data, draft_id, payload.get("reason") or "人工拒绝")
    original = path.read_text(encoding="utf-8")
    backup_base = _backup_path()
    backup = backup_base.with_name(f"{run_date}-drafts.{backup_base.name}.json")
    backup.write_text(original, encoding="utf-8")
    _atomic_write_json(path, data)
    (ROOT / "out" / f"{run_date}-review.md").write_text(render_queue(data), encoding="utf-8")
    discovered = load_json(ROOT / "out" / f"{run_date}-discovered.json", {})
    (ROOT / "out" / f"{run_date}-report.md").write_text(render_report(run_date, discovered, data), encoding="utf-8")
    return {
        "ok": True, "date": run_date, "draft_id": draft_id, "action": action,
        "status": draft["status"],
        "review_history": len(draft.get("review_history", [])),
        "backup": str(backup.relative_to(ROOT)),
        "message": {
            "select_variant": "已切换评论版本并写入真实批次",
            "edit": "人工改写已复验并写入真实批次",
            "approve": "已批准并写入真实批次；发送仍需人工确认",
            "reject": "已拒绝并写入真实批次",
        }[action],
    }


REASON_MESSAGES = {
    "minimum_interval_not_met": "距上次发送不足最短间隔（防频控冷却）",
    "account_disabled": "账号未启用",
    "account_restricted": "账号受限",
    "account_in_cooldown": "账号冷却中",
    "global_daily_limit": "今日真实外发额度已用完",
    "account_daily_limit": "该账号今日额度已用完",
    "account_not_found": "未找到指定账号",
    "no_available_account": "暂无可用账号",
    "post_reentry_block": "该帖已有发送记录，不可重复发送",
    "draft_already_assigned_to_another_account": "该草稿已分配给其他账号",
}


def friendly_send_error(summary, stderr_text):
    """把发送脚本的结构化原因码转成 UI 可读的中文提示。"""
    reasons = list(summary.get("blocked") or [])
    for warning in summary.get("simulation_warnings") or []:
        reasons.extend(warning.get("unavailable_reasons") or [])
    messages = []
    for reason in dict.fromkeys(reasons):
        text = REASON_MESSAGES.get(reason, reason)
        if reason == "minimum_interval_not_met":
            try:
                records = read_jsonl(ROOT / "state" / "sent_log.jsonl")
                last = max(
                    (item.get("timestamp") for item in records if item.get("submission_attempted") or item.get("external_posted")),
                    default="",
                )
                if last:
                    interval = int(load_json(ROOT / "config" / "strategy.json", {}).get("minimum_interval_minutes", 30))
                    ready = datetime.fromisoformat(last) + timedelta(minutes=interval)
                    if ready > datetime.now():
                        text += f"，约 {ready.strftime('%H:%M')} 后可再发"
            except (ValueError, TypeError, OSError):
                pass
        messages.append(text)
    if not messages:
        return "发送未执行：" + (stderr_text.strip()[-200:] or "发送脚本返回失败，请稍后重试")
    return "发送未执行（评论没有发出、额度未占用）：" + "；".join(messages)


def ui_send_draft(payload):
    """UI 显式授权的单条真实发送：浏览器自动填入并点击发送按钮；可见性仍需人工确认。"""
    run_date, draft_id, path, data = _load_batch_drafts(payload)
    from accounts import load_accounts
    draft = next((item for item in data.get("drafts", []) if item.get("id") == draft_id), None)
    if not draft:
        raise ValueError("草稿不存在")
    if draft.get("status") not in {"approved"}:
        raise ValueError(f"草稿状态为 {draft.get('status')}，只有已批准草稿可发送")
    account = next((item for item in load_accounts().get("accounts", []) if item.get("enabled")), None)
    if not account:
        raise RuntimeError("没有已启用的账号；先在终端运行 xhs_auth.py 扫码登录并恢复账号状态")
    command = [
        sys.executable, str(ROOT / "scripts" / "send_comments.py"),
        "--drafts", str(path), "--account", account["id"],
        "--mode", "browser", "--confirm", "--auto-submit",
        "--draft-id", draft_id, "--limit", "1",
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=180, cwd=str(ROOT))
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("发送超时（浏览器流程未在 180 秒内完成）；请到原帖人工核验是否已发出") from error
    summary = {}
    for line in reversed(result.stdout.strip().splitlines()):
        try:
            summary = json.loads(line)
            break
        except json.JSONDecodeError:
            continue
    if result.returncode != 0:
        raise RuntimeError(friendly_send_error(summary, result.stderr or ""))
    status = summary.get("statuses", [None])[0] if isinstance(summary.get("statuses"), list) and summary.get("statuses") else None
    if status in {"risk_blocked", "submission_unknown"}:
        raise RuntimeError(f"发送流程返回 {status}；已自动停止，请人工核验原帖，禁止重试")
    return {
        "ok": True, "draft_id": draft_id, "status": status,
        "summary": summary,
        "next_step": "请打开小红书原帖确认评论已可见；可见后点击「确认可见」补记状态。若评论不可见请点「未可见」记录失败。",
    }


def ui_confirm_visibility(payload):
    """人工在平台上确认评论可见后，补记 confirmed_posted（或不可见失败）。"""
    run_date, draft_id, path, _ = _load_batch_drafts(payload)
    visible = payload.get("visible")
    if visible not in {True, False, None}:
        raise ValueError("visible 必须为 true、false 或 null（恢复重试）")
    if visible is None:
        target_status, note = "approved", "UI 恢复为可发送（上次发送未完成）"
    else:
        target_status = "confirmed_posted" if visible else "send_failed"
        note = "UI 人工确认可见性" if visible else "UI 人工核验评论不可见"
    command = [
        sys.executable, str(ROOT / "scripts" / "send_status.py"),
        "--drafts", str(path), "--draft-id", draft_id,
        "--status", target_status, "--note", note,
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, cwd=str(ROOT))
    if result.returncode != 0:
        raise RuntimeError("补记失败：" + ((result.stderr or result.stdout) or "").strip()[-300:])
    return {"ok": True, "draft_id": draft_id, "recorded": target_status}


def parse_markdown(text):
    """Convert the project's simple Markdown reports into UI blocks."""
    blocks = []
    paragraph = []

    def flush():
        if paragraph:
            blocks.append({"type": "paragraph", "text": " ".join(paragraph)})
            paragraph.clear()

    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            flush()
            continue
        heading = re.match(r"^(#{1,3})\s+(.*)$", line)
        if heading:
            flush()
            blocks.append({
                "type": "heading", "level": len(heading.group(1)), "text": heading.group(2),
            })
            continue
        if line.startswith("> "):
            flush()
            blocks.append({"type": "quote", "text": line[2:]})
            continue
        item = re.match(r"^(\s*)-\s+(.*)$", line)
        if item:
            flush()
            blocks.append({
                "type": "item", "depth": len(item.group(1)) // 2, "text": item.group(2),
            })
            continue
        paragraph.append(line.strip())
    flush()
    return blocks


def compact_variant(variant):
    return {
        "style": variant.get("style", ""),
        "text": variant.get("text", ""),
        "used_evidence": variant.get("used_evidence", []),
        "addressed_detail": variant.get("addressed_detail", ""),
        "diagnosis": variant.get("diagnosis", ""),
        "micro_action": variant.get("micro_action", ""),
        "product_bridge": variant.get("product_bridge", ""),
        "interest_hook": variant.get("interest_hook", ""),
    }


def image_summary(draft):
    decision = draft.get("image_decision") or {}
    if decision.get("should_attach") and draft.get("image_path"):
        return "已匹配真实素材，将随评论发送"
    if decision.get("status") == "missing_real_asset":
        return "未匹配真实素材，本次不带图"
    if draft.get("demo_image_decision"):
        return "仅演示配图，不可发布"
    return decision.get("status") or "未评估"


def compact_draft(draft):
    return {
        "id": draft.get("id", ""),
        "post_id": draft.get("post_id", ""),
        "post_title": draft.get("post_title", ""),
        "post_url": draft.get("post_url", ""),
        "pain_point": draft.get("pain_point", ""),
        "pain_points": draft.get("pain_points", []),
        "status": draft.get("status", ""),
        "priority_score": draft.get("priority_score"),
        "priority_band": draft.get("priority_band", ""),
        "priority_reasons": draft.get("priority_reasons", []),
        "intent": draft.get("intent", ""),
        "resolution_status": draft.get("resolution_status", ""),
        "analysis_source": draft.get("analysis_source", ""),
        "review_flags": draft.get("review_flags", []),
        "analysis_basis": draft.get("analysis_basis", {}),
        "content_generation": draft.get("content_generation", {}),
        "product_point": draft.get("product_point", {}),
        "selected_variant": draft.get("selected_variant", 0),
        "variants": [compact_variant(item) for item in draft.get("variants", []) if isinstance(item, dict)],
        "risk_checks": draft.get("risk_checks", {}),
        "image_decision": draft.get("image_decision", {}),
        "image_note": draft.get("image_note", ""),
        "image_summary": image_summary(draft),
        "normalization_warnings": draft.get("normalization_warnings", []),
    }


def build_report_view(file_name):
    """Build a designed UI view from the JSON sources behind the Markdown files."""
    from collections import Counter
    from send_state import batch_records, load_sent_records

    run_date = file_name[:10]
    discovered = load_json(ROOT / "out" / f"{run_date}-discovered.json", {})
    drafts_data = load_json(ROOT / "out" / f"{run_date}-drafts.json", {})
    drafts = [compact_draft(item) for item in drafts_data.get("drafts", []) if isinstance(item, dict)]
    sent_records = sorted(
        batch_records(load_sent_records(ROOT), run_date),
        key=lambda item: item.get("timestamp", ""),
    )
    selected = discovered.get("selected", [])
    semantic = discovered.get("semantic_metadata", {})
    content = drafts_data.get("content_metadata", {})
    bands = Counter(item.get("priority_band", "unknown") for item in drafts)
    pains = Counter(
        pain for item in drafts
        for pain in (item.get("pain_points") or [item.get("pain_point") or "general"])
    )
    rejections = Counter(item.get("reason", "unknown") for item in discovered.get("rejected", []))
    statuses = Counter(item.get("status", "unknown") for item in drafts)
    notes = []
    collection = discovered.get("collection_metadata") or {}
    if collection.get("errors"):
        notes.append({"tone": "amber", "text": f"检索异常 {len(collection['errors'])} 条，未把阻断页面视为成功"})
    if semantic.get("errors"):
        notes.append({"tone": "amber", "text": f"语义异常 {len(semantic['errors'])} 条，已回退规则"})
    if content.get("errors"):
        notes.append({"tone": "amber", "text": f"内容生成异常 {len(content['errors'])} 帖，已回退模板"})
    if not sent_records:
        notes.append({"tone": "neutral", "text": "当天没有真实发送记录；dry-run 与人工批准不计为外发"})
    return {
        "kpis": [
            {"label": "新增候选", "value": len(selected), "note": "通过确定性边界与语义筛选"},
            {"label": "筛选复核", "value": len(discovered.get("review_queue", [])), "note": "未生成评论，未永久排除"},
            {"label": "评论草稿", "value": len(drafts), "note": f"模板回退 {content.get('fallback_count', 0)} 帖"},
            {"label": "确认外发", "value": sum(1 for item in sent_records if item.get("external_posted")), "note": f"发送记录 {len(sent_records)} 条"},
        ],
        "pipeline": [
            {"label": "语义分析", "value": semantic.get("semantic_count", 0), "suffix": "帖", "note": f"规则回退 {semantic.get('fallback_count', 0)} · 缓存 {semantic.get('cache_hits', 0)}"},
            {"label": "前置跳过", "value": semantic.get("skipped_before_semantic", 0), "suffix": "帖", "note": "廉价边界，未调用模型"},
            {"label": "媒体理解", "value": discovered.get("media_applied_count", 0), "suffix": "帖", "note": "图片 OCR / 视频转写"},
            {"label": "内容生成", "value": content.get("generated_count", 0), "suffix": "帖", "note": f"模板回退 {content.get('fallback_count', 0)}"},
        ],
        "bands": dict(sorted(bands.items())),
        "pains": dict(sorted(pains.items(), key=lambda item: (-item[1], item[0]))),
        "rejections": dict(sorted(rejections.items(), key=lambda item: (-item[1], item[0]))),
        "statuses": dict(sorted(statuses.items())),
        "review_kpis": [
            {"label": "待审核", "value": statuses.get("pending_review", 0), "note": "可进入人工审稿"},
            {"label": "待改写", "value": statuses.get("needs_copy_edit", 0), "note": "模板评论需人工改写"},
            {"label": "已批准", "value": statuses.get("approved", 0), "note": "等待人工发送确认"},
            {"label": "已拒绝/阻断", "value": statuses.get("rejected", 0) + statuses.get("blocked", 0), "note": "不再进入发送队列"},
        ],
        "review_queue": discovered.get("review_queue", []),
        "send_records": [{
            "post_title": item.get("post_title") or item.get("post_id", ""),
            "status": item.get("status", ""),
            "account_id": item.get("account_id", ""),
            "timestamp": item.get("timestamp", ""),
            "comment": item.get("comment", ""),
            "used_evidence": item.get("used_evidence", []),
            "note": item.get("note") or item.get("error", ""),
        } for item in sent_records],
        "drafts": drafts,
        "versions": {"scoring": discovered.get("scoring_version", "unknown"), "config": discovered.get("config_version", "unknown"), "prompt": semantic.get("prompt_version", "unknown")},
        "collection": collection,
        "notes": notes,
    }


def report_payload(file_name):
    """Designed view plus the untouched Markdown blocks for the UI appendix."""
    if not REPORT_NAME.match(file_name or ""):
        raise ValueError("invalid_report_name")
    path = ROOT / "out" / file_name
    if not path.is_file():
        raise FileNotFoundError(file_name)
    text = path.read_text(encoding="utf-8")
    return {
        "name": file_name,
        "date": file_name[:10],
        "kind": "report" if file_name.endswith("-report.md") else "review",
        "read_only": True,
        "raw_url": "/reports/" + file_name,
        "blocks": parse_markdown(text),
        "view": build_report_view(file_name),
    }


def send_json(handler, payload, status=200):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    handler.wfile.write(body)


class Handler(SimpleHTTPRequestHandler):
    def end_headers(self):
        buffered = getattr(self, "_headers_buffer", [])
        if not any(line.lower().startswith(b"cache-control:") for line in buffered):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        if self.path == "/api/demo":
            send_json(self, demo_payload())
            return
        if self.path == "/api/run":
            try:
                send_json(self, run_payload())
            except FileNotFoundError:
                send_json(self, {"available": False})
            return
        if self.path == "/api/batch":
            try:
                send_json(self, {"ok": True, "batch": run_payload(), "last": ops_payload()["last"]})
            except FileNotFoundError:
                send_json(self, {"available": False})
            return
        if self.path == "/api/demo-assets":
            config = load_demo_asset_library(ROOT)
            for asset in config["assets"]:
                asset["still_url"] = "/assets/demo/" + Path(asset["still_path"]).name
            send_json(self, config)
            return
        if self.path == "/api/ops":
            send_json(self, ops_payload())
            return
        if self.path == "/api/accounts":
            send_json(self, accounts_payload())
            return
        if self.path == "/api/settings":
            send_json(self, settings_payload())
            return
        if self.path.startswith("/api/report?"):
            params = parse_qs(urlsplit(self.path).query)
            try:
                payload = report_payload(params.get("file", [""])[0])
            except (ValueError, FileNotFoundError):
                self.send_error(404, "Report not found")
                return
            send_json(self, payload)
            return
        if self.path.startswith("/reports/"):
            name = self.path[len("/reports/"):].split("?", 1)[0]
            if REPORT_NAME.match(name):
                path = ROOT / "out" / name
                if path.is_file():
                    body = path.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(body)
                    return
            self.send_error(404, "Report not found")
            return
        super().do_GET()

    def translate_path(self, path):
        prefix = "/assets/demo/"
        if path.startswith(prefix):
            name = Path(path[len(prefix):]).name
            return str(ROOT / "assets/demo" / name)
        return super().translate_path(path)

    def do_POST(self):
        if self.path not in {"/api/settings", "/api/automation", "/api/review", "/api/send", "/api/send-confirm", "/api/accounts-mutate"}:
            self.send_error(405, "Method not allowed")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1_000_000:
                raise ValueError("请求体过大或为空")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError("请求体必须是 JSON 对象")
            if self.path == "/api/settings":
                result = save_settings_edits(body.get("patch"))
            elif self.path == "/api/review":
                result = apply_review_action(body)
            elif self.path == "/api/send":
                result = ui_send_draft(body)
            elif self.path == "/api/send-confirm":
                result = ui_confirm_visibility(body)
            elif self.path == "/api/accounts-mutate":
                result = accounts_mutate(body)
            else:
                action = body.get("action")
                if action not in {"enable", "disable"}:
                    raise ValueError("action 必须是 enable 或 disable")
                result = set_auto_send(action == "enable", body.get("confirm"))
            send_json(self, result)
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            send_json(self, {"ok": False, "error": str(error)}, status=400)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            send_json(self, {"ok": False, "error": str(error)}, status=500)


def main():
    parser = argparse.ArgumentParser(description="启动本地只读 UI 原型")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port 必须在 1～65535 之间")
    handler = partial(Handler, directory=str(UI_ROOT))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    print(f"UI 原型：http://127.0.0.1:{args.port}")
    print("仅本机访问；演示数据为合成数据，不会执行采集或真实发送。按 Ctrl+C 停止。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
