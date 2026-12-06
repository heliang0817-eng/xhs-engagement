from pathlib import Path

from lib.state import load_json


def load_product_config(root):
    root = Path(root)
    config = load_json(root / "config/product_points.json", {})
    local_path = root / "config/product_points.local.json"
    if local_path.exists():
        local = load_json(local_path, {})
        if not isinstance(local, dict):
            raise ValueError("config/product_points.local.json 必须是 JSON 对象")
        config = {**config, **local}
    return config
