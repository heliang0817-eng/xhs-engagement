import argparse
import re
from pathlib import Path
from urllib.parse import urljoin

from lib.state import load_json, save_json

ROOT = Path(__file__).resolve().parents[1]
AUTH_FAILURE_STATUSES = {
    "account_identity_not_configured", "account_identity_check_unavailable",
    "auth_expired", "account_identity_unavailable", "account_identity_mismatch",
}


class AccountAuthError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def author_id_from_url(url):
    match = re.search(r"/user/profile/([0-9a-zA-Z_-]+)", url or "")
    return match.group(1) if match else None


def verify_account_identity(page, account, browser_config):
    expected = account.get("xhs_author_id")
    if not expected:
        raise AccountAuthError("account_identity_not_configured", "账号未登记 xhs_author_id，不能确认当前登录身份。")
    selectors = browser_config.get("selectors", {})
    selector = selectors.get("current_account_profile")
    if not selector:
        raise AccountAuthError("account_identity_check_unavailable", "当前账号主页选择器尚未实测校准，不能确认登录身份。")
    page.goto(browser_config.get("auth_check_url", "https://www.xiaohongshu.com"), wait_until="domcontentloaded")
    body = page.content()
    if any(word in body for word in browser_config.get("auth_words", [])):
        raise AccountAuthError("auth_expired", "登录态已失效，请重新由本人扫码登录。")
    href = page.locator(selector).first.get_attribute("href")
    current = author_id_from_url(urljoin(browser_config.get("auth_check_url", "https://www.xiaohongshu.com"), href or ""))
    if not current:
        raise AccountAuthError("account_identity_unavailable", "页面未提供当前账号主页 ID，不能继续发送。")
    if current != expected:
        raise AccountAuthError("account_identity_mismatch", "当前登录账号与本地分配账号不一致，已停止发送。")
    return current


def save_configured_identity(account_id, author_id):
    path = ROOT / "config/accounts.local.json"
    if not path.exists() or not author_id:
        return False
    data = load_json(path, {})
    matches = [item for item in data.get("accounts", []) if item.get("id") == account_id]
    if len(matches) != 1:
        return False
    matches[0]["xhs_author_id"] = author_id
    save_json(path, data)
    return True


def main():
    parser = argparse.ArgumentParser(description="人工扫码登录并保存登录态；不自动绕过验证码")
    parser.add_argument("--account", required=True)
    parser.add_argument("--xhs-author-id", help="可选：登记当前账号主页的稳定作者 ID")
    parser.add_argument("--check", action="store_true", help="只检查登录态文件和身份配置，不验证在线有效性")
    args = parser.parse_args()
    state_path = ROOT / "secrets/xhs" / f"{args.account}.json"

    if args.check:
        data = load_json(ROOT / "config/accounts.local.json", {})
        account = next((item for item in data.get("accounts", []) if item.get("id") == args.account), {})
        print({
            "account": args.account,
            "login_state_exists": state_path.exists(),
            "identity_configured": bool(account.get("xhs_author_id")),
            "online_validity_checked": False,
        })
        return

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("浏览器功能为可选依赖：pip install playwright && playwright install chromium")

    state_path.parent.mkdir(parents=True, exist_ok=True)
    print("将打开浏览器，请你本人完成扫码或短信登录；出现验证码请人工处理，脚本不会绕过。")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            context = browser.new_context()
            page = context.new_page()
            page.goto("https://www.xiaohongshu.com")
            input("登录完成并进入本人的个人主页后，回到终端按回车保存登录态：")
            author_id = args.xhs_author_id or author_id_from_url(page.url)
            context.storage_state(path=str(state_path))
        finally:
            browser.close()
    identity_saved = save_configured_identity(args.account, author_id)
    print(f"登录态已保存到 {state_path}（被 Git 忽略，不要外发）")
    if identity_saved:
        print("已将稳定作者 ID 保存到本地账号配置，用于发送前身份核对。")
    else:
        print("未自动保存作者 ID；请从本人主页 URL 获取后使用 --xhs-author-id 重新登记。")


if __name__ == "__main__":
    main()
