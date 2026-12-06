import argparse
import copy
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from image_decision import refresh_draft_images
from lib.state import load_json, save_json
from review_queue import record_review, validate_selected_variant

ROOT = Path(__file__).resolve().parents[1]


def load_automation(root=ROOT):
    root = Path(root)
    default = load_json(root / "config/automation.example.json", {})
    local_path = root / "config/automation.local.json"
    local = load_json(local_path, {}) if local_path.exists() else {}
    return {**default, **local, "configured": local_path.exists()}


def full_auto_block(config, mode, confirm):
    reasons = []
    if mode != "browser":
        reasons.append("full_auto_requires_browser_mode")
    if not confirm:
        reasons.append("explicit_confirm_required")
    if not config.get("configured"):
        reasons.append("automation_local_config_missing")
    if config.get("enabled") is not True:
        reasons.append("automation_not_enabled")
    if config.get("auto_submit") is not True:
        reasons.append("auto_submit_not_enabled")
    return reasons


def auto_eligibility_issues(draft, data, config):
    issues = []
    if data.get("input_source") not in config.get("allowed_input_sources", []):
        issues.append("input_source_not_allowed")
    generation = draft.get("content_generation", {})
    if generation.get("source") not in config.get("allowed_content_sources", []):
        issues.append("content_source_not_allowed")
    host = (urlparse(draft.get("post_url", "")).hostname or "").lower()
    if host not in config.get("allowed_post_hosts", []):
        issues.append("post_host_not_allowed")
    if draft.get("review_flags"):
        issues.append("semantic_review_required")
    risk = draft.get("risk_checks", {})
    for field in ("banned_or_fabricated_claims", "naturalness_flags", "copy_edit_flags"):
        if risk.get(field):
            issues.append(field)
    if not risk.get("product_point_verified") or not draft.get("product_point"):
        issues.append("product_point_not_verified")
    demo_image = draft.get("demo_image_decision", {})
    if demo_image.get("publishable") is False or demo_image.get("asset_type") == "official_screenshot":
        issues.append("demo_image_not_publishable")
    image = draft.get("image_decision", {})
    if image.get("asset_type") == "live_photo" or image.get("publish_mode") == "manual_live_photo":
        issues.append("manual_live_photo_required")
    return sorted(set(issues))


def prepare_full_auto_drafts(data, strategy, content_config, config, max_posts=None):
    limit = int(config.get("max_posts_per_run", 1) if max_posts is None else max_posts)
    drafts = data.get("drafts", [])
    summary = {"auto_approved": [], "skipped": []}
    for draft in drafts:
        if draft.get("status") not in {"pending_review", "needs_copy_edit"}:
            continue
        candidate = copy.deepcopy(draft)
        if candidate.get("status") == "needs_copy_edit":
            summary["skipped"].append({"draft_id": draft.get("id"), "reasons": ["template_requires_human_copy_edit"]})
            continue
        if len(summary["auto_approved"]) >= limit:
            summary["skipped"].append({"draft_id": draft.get("id"), "reasons": ["full_auto_run_limit"]})
            continue
        style = config.get("style_by_pain", {}).get(candidate.get("pain_point"), "light_suggestion")
        index = next((i for i, item in enumerate(candidate.get("variants", [])) if item.get("style") == style), None)
        if index is not None:
            candidate["selected_variant"] = index
            candidate["auto_selected_style"] = style
        refresh_draft_images([candidate], ROOT)
        issues = auto_eligibility_issues(candidate, data, config)
        if not issues:
            try:
                validate_selected_variant(candidate, strategy, content_config)
            except ValueError:
                issues = ["comment_validation_failed"]
        if issues:
            summary["skipped"].append({"draft_id": draft.get("id"), "reasons": issues})
            continue
        for field in ("selected_variant", "auto_selected_style", "image_decision", "image_path", "image_note"):
            if field in candidate:
                draft[field] = candidate[field]
        draft["status"] = "approved"
        draft["approval_mode"] = "full_auto"
        record_review(draft, "auto_approve", "full_auto_validation_passed")
        summary["auto_approved"].append(draft["id"])
    refresh_draft_images(drafts, ROOT)
    return summary


def main():
    parser = argparse.ArgumentParser(description="管理本机全自动开关；默认关闭，启用不会修改发送额度")
    parser.add_argument("action", choices=["init", "status", "enable", "disable"])
    parser.add_argument("--auto-submit", action="store_true", help="启用时显式允许浏览器自动点击发送")
    parser.add_argument("--time", help="启用时同时设置每日运转时间，格式 HH:MM")
    args = parser.parse_args()
    path = ROOT / "config/automation.local.json"
    if args.time:
        try:
            datetime.strptime(args.time, "%H:%M")
        except ValueError:
            raise SystemExit("--time 必须是 HH:MM 格式，例如 09:30")

    if args.action == "init":
        if path.exists():
            raise SystemExit("本地全自动配置已存在，未覆盖")
        save_json(path, load_json(ROOT / "config/automation.example.json", {}))
        print(f"已创建 {path.relative_to(ROOT)}，enabled 和 auto_submit 仍为 false")
        return
    if args.action == "status":
        print(json.dumps(load_automation(ROOT), ensure_ascii=False, indent=2))
        return
    if not path.exists():
        raise SystemExit("先运行 automation.py init 创建默认关闭的本地配置")
    data = load_json(path, {})
    if args.action == "enable":
        if not args.auto_submit:
            raise SystemExit("启用全自动必须显式加 --auto-submit；发送时仍需 --full-auto --confirm")
        data["enabled"] = True
        data["auto_submit"] = True
        if args.time:
            data["daily_run_time"] = args.time
    else:
        data["enabled"] = False
        data["auto_submit"] = False
    save_json(path, data)
    print({"enabled": data["enabled"], "auto_submit": data["auto_submit"], "daily_run_time": data.get("daily_run_time", "09:00"), "daily_limits_changed": False})


if __name__ == "__main__":
    main()
