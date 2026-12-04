class DryRunAdapter:
    name = "dry_run"

    def process(self, draft):
        return {"draft_id": draft["id"], "status": "dry_run", "external_posted": False}


class ManualAdapter:
    name = "manual"

    def process(self, draft):
        if draft.get("status") != "approved":
            return {"draft_id": draft["id"], "status": "skipped_not_approved", "external_posted": False}
        return {"draft_id": draft["id"], "status": "awaiting_manual_post", "external_posted": False}


class BrowserAdapter:
    name = "browser"

    def process(self, draft):
        raise NotImplementedError("不实现自动直发、验证码绕过或风控规避；真实账号仅走人工确认后的手动发布。")


def get_adapter(name):
    adapters = {"dry_run": DryRunAdapter, "manual": ManualAdapter, "browser": BrowserAdapter}
    if name not in adapters:
        raise ValueError(f"unknown adapter: {name}")
    return adapters[name]()
