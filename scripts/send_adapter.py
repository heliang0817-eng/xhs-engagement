from pathlib import Path

from image_decision import BROWSER_STILL_SUFFIXES
from lib.media import inspect_image
from xhs_auth import verify_account_identity

ROOT = Path(__file__).resolve().parents[1]
RISK_WORDS = ["安全验证", "账号异常", "操作频繁", "请完成验证"]


def auto_submit_authorized(strategy):
    return strategy.get("_full_auto_authorized") is True and strategy.get("browser", {}).get("auto_submit", False) is True


class DryRunAdapter:
    name = "dry_run"

    def process(self, draft, account=None, **kwargs):
        return {"draft_id": draft["id"], "status": "dry_run", "external_posted": False}


class ManualAdapter:
    name = "manual"

    def process(self, draft, account=None, **kwargs):
        if draft.get("status") != "approved":
            return {"draft_id": draft["id"], "status": "skipped_not_approved", "external_posted": False}
        with_image = bool(kwargs.get("with_image"))
        return {
            "draft_id": draft["id"],
            "status": "awaiting_manual_post",
            "external_posted": False,
            "with_image": with_image,
            "image_path": draft.get("image_path") if with_image else None,
            "asset_type": draft.get("image_decision", {}).get("asset_type") if with_image else None,
            "motion_path": draft.get("image_decision", {}).get("motion_path") if with_image else None,
        }


def verify_filled_comment(locator, expected):
    try:
        actual = locator.input_value()
    except Exception:
        actual = locator.text_content()
    if (actual or "").strip() != expected.strip():
        raise RuntimeError("评论框内容核对失败，不能继续发送。")


def wait_for_image_upload(page, selectors, timeout_ms):
    selector = selectors.get("image_uploaded")
    if not selector:
        raise RuntimeError("图片上传完成选择器尚未实测校准，不能确认附件已上传。")
    locator = page.locator(selector).first
    locator.wait_for(state="visible", timeout=timeout_ms)
    if not locator.is_visible():
        raise RuntimeError("图片上传完成元素不可见，不能继续发送。")


def upload_static_image(page, image_path, selectors, timeout_ms):
    page.locator(selectors["image_input"]).set_input_files(str(image_path))
    wait_for_image_upload(page, selectors, timeout_ms)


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
        if not account.get("storage_state") or not state_path.is_file():
            raise RuntimeError("登录态文件不存在，先运行 xhs_auth.py 由本人扫码登录。")
        image_path = ROOT / (draft.get("image_path") or "")
        if with_image:
            decision = draft.get("image_decision", {})
            if decision.get("should_attach") is not True:
                raise PermissionError("不能绕过配图决策强行带图；先重新生成并人工审核草稿。")
            if decision.get("asset_type") == "live_photo":
                raise RuntimeError("手机实拍动图需人工在平台上传并确认动态效果，不自动降级为静态图。")
            if image_path.suffix.lower() not in BROWSER_STILL_SUFFIXES or not image_path.is_file():
                raise RuntimeError("真实配图必须是已登记的本地 JPG、JPEG、PNG 或 WebP 文件。")
            media_issues = inspect_image(image_path)["issues"]
            if media_issues:
                raise RuntimeError("真实配图未通过内容校验：" + ", ".join(media_issues))
            if not selectors.get("image_input") or not selectors.get("image_uploaded"):
                raise RuntimeError("带图发送的图片输入框与上传完成选择器尚未实测校准。")
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise RuntimeError("可选依赖缺失：pip install playwright && playwright install chromium")

        variant = draft["variants"][draft.get("selected_variant", 0)]
        on_phase = kwargs.get("on_phase")
        notify = on_phase if callable(on_phase) else lambda phase: None
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=bool(browser_config.get("headless", False)))
            try:
                context = browser.new_context(
                    storage_state=str(state_path),
                    viewport=browser_config.get("viewport") or {"width": 1280, "height": 800},
                )
                page = context.new_page()
                verify_account_identity(page, account, browser_config)
                page.goto(draft["post_url"], wait_until="domcontentloaded")
                if any(word in page.content() for word in RISK_WORDS):
                    return {"draft_id": draft["id"], "status": "risk_blocked", "external_posted": False}
                comment_locator = page.locator(selectors["comment_input"])
                comment_locator.click(force=True)
                page.wait_for_timeout(800)
                comment_locator.fill(variant["text"])
                verify_filled_comment(comment_locator, variant["text"])
                if with_image:
                    upload_static_image(
                        page, image_path, selectors,
                        int(browser_config.get("upload_timeout_ms", 30000)),
                    )
                if auto_submit_authorized(strategy):
                    verify_filled_comment(comment_locator, variant["text"])
                    if with_image:
                        wait_for_image_upload(
                            page, selectors, int(browser_config.get("upload_timeout_ms", 30000)),
                        )
                    notify("before_submit")
                    page.locator(selectors["submit_button"]).click()
                    notify("after_submit")
                    page.wait_for_timeout(2000)
                    risk = any(word in page.content() for word in RISK_WORDS)
                    return {
                        "draft_id": draft["id"],
                        "status": "risk_blocked" if risk else "submitted_unverified",
                        "external_posted": False,
                        "submission_attempted": True,
                        "verification": "需人工确认评论实际可见后，才计为发送成功",
                    }
                answer = input("已填入草稿。人工点击后，若已看到评论请输入 visible；仅点击但未确认请输入 posted；未发送直接回车：")
                answer = answer.strip().lower()
                confirmed = answer == "visible"
                attempted = answer in {"posted", "visible"}
                if attempted:
                    notify("after_submit")
                return {
                    "draft_id": draft["id"],
                    "status": "confirmed_posted" if confirmed else "submitted_unverified" if attempted else "filled_not_posted",
                    "external_posted": confirmed,
                    "submission_attempted": attempted,
                }
            finally:
                browser.close()


def get_adapter(name):
    adapters = {"dry_run": DryRunAdapter, "manual": ManualAdapter, "browser": BrowserAdapter}
    if name not in adapters:
        raise ValueError(f"unknown adapter: {name}")
    return adapters[name]()
