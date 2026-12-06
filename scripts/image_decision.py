from pathlib import Path

from lib.media import inspect_image
from lib.state import load_json

ASSET_TYPES = {"live_photo", "real_photo"}
STILL_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
BROWSER_STILL_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
MOTION_SUFFIXES = {".mov", ".mp4"}


def load_demo_asset_library(root):
    """Load official screenshots for UI demonstration only; never usable for sending."""
    root = Path(root)
    config = load_json(root / "config/image_assets.demo.json", {})
    if config.get("purpose") != "local_ui_demo_only" or config.get("publishable") is not False:
        raise ValueError("演示素材库必须标记为 local_ui_demo_only 且 publishable=false")
    assets = [
        asset for asset in config.get("assets", [])
        if asset.get("demo_only") is True
        and asset.get("publishable") is False
        and _file_exists(root, asset.get("still_path"), STILL_SUFFIXES)
    ]
    return {**config, "assets": assets}


def load_image_library(root):
    root = Path(root)
    config = load_json(root / "config/image_assets.json", {})
    local_path = root / "config/image_assets.local.json"
    if local_path.exists():
        local = load_json(local_path, {})
        config = {**config, **local}
    return config


def _file_exists(root, value, suffixes):
    if not value or not isinstance(value, (str, Path)):
        return False
    path = Path(value)
    if path.suffix.lower() not in suffixes:
        return False
    candidate = path if path.is_absolute() else Path(root) / path
    return candidate.is_file()


def asset_issues(asset, root):
    issues = []
    if not asset.get("id"):
        issues.append("missing_id")
    if asset.get("type") not in ASSET_TYPES:
        issues.append("unsupported_asset_type")
    if asset.get("enabled", True) is not True:
        issues.append("disabled")
    if asset.get("authorization_verified") is not True:
        issues.append("authorization_not_verified")
    if asset.get("privacy_reviewed") is not True:
        issues.append("privacy_not_reviewed")
    if asset.get("ai_generated", True) is not False:
        issues.append("ai_or_unknown_origin")
    kind = asset.get("type")
    if asset.get("source") != "phone_camera":
        issues.append("not_phone_camera")
    still_path = asset.get("still_path")
    if not _file_exists(root, still_path, STILL_SUFFIXES):
        issues.append("still_file_missing_or_unsupported")
    elif kind == "real_photo":
        candidate = Path(still_path)
        if not candidate.is_absolute():
            candidate = Path(root) / candidate
        issues.extend(inspect_image(candidate)["issues"])
    if kind == "live_photo" and not _file_exists(root, asset.get("motion_path"), MOTION_SUFFIXES):
        issues.append("motion_file_missing_or_unsupported")
    return issues


def asset_is_usable(asset, root):
    """Only consented, reviewed, non-fabricated local media can enter selection."""
    return not asset_issues(asset, root)


def _result(version, recommended, attach, status, reason, preferred, asset=None):
    asset = asset or {}
    return {
        "policy_version": version,
        "image_recommended": recommended,
        "should_attach": attach,
        "status": status,
        "reason": reason,
        "preferred_formats": preferred,
        "asset_id": asset.get("id") if attach else None,
        "asset_type": asset.get("type") if attach else None,
        "image_path": asset.get("still_path") if attach else None,
        "motion_path": asset.get("motion_path") if attach and asset.get("type") == "live_photo" else None,
        "publish_mode": "manual_live_photo" if attach and asset.get("type") == "live_photo" else "standard",
        "requires_human_review": True,
    }


def decide_image(post, comment, product_point, assets, config, root, used_asset_ids=None):
    """Decide after comment generation; never synthesize a fallback marketing image."""
    used_asset_ids = used_asset_ids or set()
    version = config.get("version", "image-v2")
    priority = config.get("format_priority", ["live_photo", "real_photo"])
    point_id = (product_point or {}).get("id")
    text = comment.get("text", "")
    brand_terms = [term.lower() for term in config.get("brand_terms", ["tappreading", "奇奇学"])]
    has_product_reference = any(term in text.lower() for term in brand_terms if term)
    if not point_id or not has_product_reference:
        return _result(version, False, False, "not_needed", "comment_does_not_demonstrate_a_product_point", [])
    if point_id not in config.get("visual_product_points", []):
        return _result(version, False, False, "not_needed", "product_point_has_no_verified_visual_representation", [])

    primary_pain = post.get("pain_point", "general")
    candidates = []
    for asset in assets:
        if asset.get("id") in used_asset_ids or not asset_is_usable(asset, root):
            continue
        kind = asset["type"]
        if kind not in priority:
            continue
        pain_points = asset.get("pain_points", [])
        point_ids = asset.get("product_point_ids", [])
        if pain_points and primary_pain not in pain_points:
            continue
        if point_ids and point_id not in point_ids:
            continue
        candidates.append(asset)

    if not candidates:
        return _result(version, True, False, "missing_real_asset", "no_unused_verified_asset_matches_comment", priority)

    def rank(asset):
        return (
            priority.index(asset["type"]),
            0 if point_id in asset.get("product_point_ids", []) else 1,
            0 if primary_pain in asset.get("pain_points", []) else 1,
            asset["id"],
        )

    selected = sorted(candidates, key=rank)[0]
    return _result(version, True, True, "pending_review", "real_asset_adds_context_to_generated_comment", priority, selected)


def image_note(decision):
    status = decision.get("status")
    kind = decision.get("asset_type")
    if status == "not_needed":
        return "本条评论不需要图片；不生成信息卡。"
    if status == "missing_real_asset":
        return "评论适合配图，但没有匹配合规且未使用的真实素材；本次不带图。"
    if kind == "live_photo":
        return "已匹配手机实拍动图；人工核对后在平台手动上传，不静默降级为静态图。"
    return "已匹配手机实拍照片；人工核对授权、隐私及其与评论的一致性。"


def attach_demo_images(drafts, demo_config, root):
    """Attach official screenshots for UI preview only; never writes real image fields."""
    used = set()
    for draft in drafts:
        point_id = (draft.get("product_point") or {}).get("id")
        primary_pain = draft.get("pain_point", "general")
        candidates = []
        match_type = "exact_point_and_pain"
        for asset in demo_config.get("assets", []):
            if asset.get("id") in used:
                continue
            point_match = bool(point_id) and point_id in asset.get("product_point_ids", [])
            pain_match = not asset.get("pain_points") or primary_pain in asset["pain_points"]
            if point_match and pain_match:
                candidates.append((0, asset))
        if not candidates:
            match_type = "pain_only"
            for asset in demo_config.get("assets", []):
                if asset.get("id") in used:
                    continue
                if not asset.get("pain_points") or primary_pain in asset["pain_points"]:
                    candidates.append((1, asset))
        if not candidates:
            match_type = "general_demo_only"
            candidates = [
                (2, asset) for asset in demo_config.get("assets", [])
                if asset.get("id") not in used
            ]
        if not candidates:
            continue

        def rank(item):
            tier, asset = item
            return (
                tier,
                0 if point_id in asset.get("product_point_ids", []) else 1,
                asset["id"],
            )

        selected = sorted(candidates, key=rank)[0][1]
        used.add(selected["id"])
        draft["demo_image_decision"] = {
            "status": "demo_only",
            "reason": "official_app_store_screenshot_for_ui_preview",
            "should_attach": True,
            "publishable": False,
            "publish_block_reason": "demo_image_not_publishable",
            "asset_id": selected["id"],
            "asset_type": selected["type"],
            "match_type": match_type,
            "point_matches_comment": point_id in selected.get("product_point_ids", []),
            "image_path": selected["still_path"],
            "label": selected.get("label"),
            "source_page": selected.get("source_page"),
        }
    return drafts


def refresh_draft_images(drafts, root, config=None):
    """Re-evaluate after a reviewer changes selected_variant; prevent batch reuse."""
    config = config or load_image_library(root)
    assets = config.get("assets", [])
    used = set()
    for draft in drafts:
        variants = draft.get("variants", [])
        if not variants:
            continue
        index = min(max(int(draft.get("selected_variant", 0)), 0), len(variants) - 1)
        post = {
            "title": draft.get("post_title", ""),
            "pain_point": draft.get("pain_point", "general"),
            "pain_points": draft.get("pain_points", []),
        }
        decision = decide_image(
            post, variants[index], draft.get("product_point"), assets, config, root, used,
        )
        decision["selected_variant"] = index
        if decision["should_attach"]:
            used.add(decision["asset_id"])
        draft["image_decision"] = decision
        draft["image_path"] = decision["image_path"]
        draft["image_note"] = image_note(decision)
    return drafts
