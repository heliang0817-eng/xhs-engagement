import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="人工扫码登录并保存登录态；不自动绕过验证码")
    parser.add_argument("--account", required=True)
    parser.add_argument("--check", action="store_true", help="只检查登录态文件是否存在")
    args = parser.parse_args()
    state_path = ROOT / "secrets/xhs" / f"{args.account}.json"

    if args.check:
        print({"account": args.account, "login_state_exists": state_path.exists()})
        return

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("浏览器功能为可选依赖：pip install playwright && playwright install chromium")

    state_path.parent.mkdir(parents=True, exist_ok=True)
    print("将打开浏览器，请你本人完成扫码或短信登录；出现验证码请人工处理，脚本不会绕过。")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto("https://www.xiaohongshu.com")
        input("登录完成并确认已进入个人主页后，回到终端按回车保存登录态：")
        context.storage_state(path=str(state_path))
        browser.close()
    print(f"登录态已保存到 {state_path}（被 Git 忽略，不要外发）")


if __name__ == "__main__":
    main()
