from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RISK_WORDS = ["安全验证", "账号异常", "操作频繁", "请完成验证"]


class DryRunAdapter:
    name = "dry_run"

    def process(self, draft, account=None, **kwargs):
        return {"draft_id": draft["id"], "status": "dry_run", "external_posted": False}


class ManualAdapter:
    name = "manual"

    def process(self, draft, account=None, **kwargs):
        if draft.get("status") != "approved":
            return {"draft_id": draft["id"], "status": "skipped_not_approved", "external_posted": False}
        return {"draft_id": draft["id"], "status": "awaiting_manual_post", "external_posted": False}


class BrowserAdapter:
    name = "browser"

    def process(self, draft, account=None, strategy=None, confirm=False, with_image=False, **kwargs):
        if account is None:
            raise NotImplementedError("必须显式选择已配置账号；不会默认使用任何真实账号。")
        if not confirm:
            raise PermissionError("真实浏览器发送需要 --confirm；默认请使用 dry_run。")
        if draft.get("status") != "approved":
            return {"draft_id": draft["id"], "status": "skipped_not_approved", "external_posted": False}
        browser_config = (strategy or {}).get("browser", {})
        selectors = browser_config.get("selectors", {})
        if not selectors.get("comment_input") or not selectors.get("submit_button"):
            raise RuntimeError("评论框与发送按钮选择器尚未按当前页面实测校准，不能假装可发送。")
        state_path = ROOT / account.get("storage_state", "")
        if not state_path.exists():
            raise RuntimeError("登录态不存在，先运行 xhs_auth.py 由本人扫码登录。")
        image_path = ROOT / draft.get("image_path", "")
        if with_image and image_path.suffix.lower() != ".png":
            raise RuntimeError("真实带图发送前请人工将 SVG 检查并导出为 PNG。")
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise RuntimeError("可选依赖缺失：pip install playwright && playwright install chromium")

        variant = draft["variants"][draft.get("selected_variant", 0)]
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=bool(browser_config.get("headless", False)))
            context = browser.new_context(storage_state=str(state_path))
            page = context.new_page()
            page.goto(draft["post_url"], wait_until="domcontentloaded")
            if any(word in page.content() for word in RISK_WORDS):
                browser.close()
                return {"draft_id": draft["id"], "status": "risk_blocked", "external_posted": False}
            page.locator(selectors["comment_input"]).fill(variant["text"])
            if with_image:
                page.locator(selectors["image_input"]).set_input_files(str(image_path))
            if browser_config.get("auto_submit", False):
                page.locator(selectors["submit_button"]).click()
                page.wait_for_timeout(2000)
                risk = any(word in page.content() for word in RISK_WORDS)
                browser.close()
                return {
                    "draft_id": draft["id"],
                    "status": "submitted_needs_review" if risk else "submitted_unverified",
                    "external_posted": True,
                    "verification": "人工检查评论是否实际可见",
                }
            answer = input("已在浏览器填入草稿。若你已在页面人工点击发送，输入 posted；否则直接回车：")
            browser.close()
            posted = answer.strip().lower() == "posted"
            return {
                "draft_id": draft["id"],
                "status": "posted_by_human_in_browser" if posted else "filled_not_posted",
                "external_posted": posted,
            }


def get_adapter(name):
    adapters = {"dry_run": DryRunAdapter, "manual": ManualAdapter, "browser": BrowserAdapter}
    if name not in adapters:
        raise ValueError(f"unknown adapter: {name}")
    return adapters[name]()
