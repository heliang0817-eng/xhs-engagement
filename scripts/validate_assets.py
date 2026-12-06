import argparse
import json
from collections import Counter
from pathlib import Path

from image_decision import asset_issues, load_image_library
from lib.config import load_product_config

ROOT = Path(__file__).resolve().parents[1]
PAIN_POINTS = {"follow_reading", "pronunciation", "persistence", "general"}


def validate_library(config, root, product_config=None):
    assets = config.get("assets", [])
    if not isinstance(assets, list):
        return {"valid": False, "errors": ["assets_must_be_a_list"], "usable": 0, "disabled": 0}
    product_config = product_config or {}
    known_points = {item.get("id") for item in product_config.get("points", [])}
    counts = Counter(item.get("id") for item in assets if isinstance(item, dict) and item.get("id"))
    results = []
    for index, asset in enumerate(assets):
        if not isinstance(asset, dict):
            results.append({"index": index, "status": "invalid", "issues": ["asset_must_be_an_object"]})
            continue
        issues = asset_issues(asset, root)
        asset_id = asset.get("id")
        if asset_id and counts[asset_id] > 1:
            issues.append("duplicate_id")
        pains = asset.get("pain_points", []) or []
        point_ids = asset.get("product_point_ids", []) or []
        if not isinstance(pains, list) or not all(isinstance(value, str) for value in pains):
            issues.append("pain_points_must_be_a_string_list")
            pains = []
        if not isinstance(point_ids, list) or not all(isinstance(value, str) for value in point_ids):
            issues.append("product_point_ids_must_be_a_string_list")
            point_ids = []
        unknown_pains = sorted(set(pains) - PAIN_POINTS)
        if unknown_pains:
            issues.append("unknown_pain_points:" + ",".join(unknown_pains))
        if known_points:
            unknown_points = sorted(set(point_ids) - known_points)
            if unknown_points:
                issues.append("unknown_product_point_ids:" + ",".join(unknown_points))
        disabled = "disabled" in issues
        remaining = [issue for issue in issues if issue != "disabled"]
        status = "disabled" if disabled and not remaining else "invalid" if remaining else "usable"
        results.append({"id": asset_id or f"index-{index}", "status": status, "issues": issues})
    invalid = [item for item in results if item["status"] == "invalid"]
    return {
        "valid": not invalid,
        "total": len(assets),
        "usable": sum(item["status"] == "usable" for item in results),
        "disabled": sum(item["status"] == "disabled" for item in results),
        "invalid": len(invalid),
        "empty_library": not assets,
        "assets": results,
    }


def main():
    parser = argparse.ArgumentParser(description="检查真实素材文件、授权、隐私和标签；不修改素材")
    parser.parse_args()
    config = load_image_library(ROOT)
    product = load_product_config(ROOT)
    result = validate_library(config, ROOT, product)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result["valid"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
