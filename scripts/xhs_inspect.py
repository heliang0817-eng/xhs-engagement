#!/usr/bin/env python3
"""只读诊断真实小红书详情页结构；不执行点赞、评论、关注或发送。"""
import argparse
import json
from pathlib import Path
from urllib.parse import quote

from lib.state import load_json
from xhs_collect import note_id_from_url

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = [
    "h1", "h2", "[id*='title']", "[class*='title']",
    "[class*='desc']", "[class*='content']", "p", "article",
]


def inspect(url, account, output_prefix):
    storage = ROOT / "secrets/xhs" / f"{account}.json"
    if not storage.exists():
        raise SystemExit(f"缺少登录态：{storage}")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            context = browser.new_context(storage_state=str(storage))
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(10000)
            page.screenshot(path=str(ROOT / f"{output_prefix}.png"), full_page=True)
            (ROOT / f"{output_prefix}.html").write_text(page.content(), encoding="utf-8")
            body = page.locator("body").inner_text(timeout=5000)
            found = []
            for selector in CANDIDATES:
                locator = page.locator(selector)
                for index in range(min(locator.count(), 8)):
                    item = locator.nth(index)
                    text = " ".join(item.inner_text(timeout=2000).split())[:240]
                    if text:
                        found.append({"selector": selector, "index": index, "text": text})
            return {
                "url": page.url,
                "title": page.title(),
                "body_preview": " ".join(body.split())[:3000],
                "candidates": found[:80],
                "screenshot": f"{output_prefix}.png",
                "html": f"{output_prefix}.html",
                "state": f"state/xhs_auth_{account}.json",
            }
        finally:
            browser.close()


def describe(page, output_prefix, account):
    page.screenshot(path=str(ROOT / f"{output_prefix}.png"), full_page=True)
    (ROOT / f"{output_prefix}.html").write_text(page.content(), encoding="utf-8")
    body = page.locator("body").inner_text(timeout=5000)
    found = []
    for selector in CANDIDATES:
        locator = page.locator(selector)
        for index in range(min(locator.count(), 8)):
            text = " ".join(locator.nth(index).inner_text(timeout=2000).split())[:240]
            if text:
                found.append({"selector": selector, "index": index, "text": text})
    return {
        "url": page.url, "title": page.title(),
        "body_preview": " ".join(body.split())[:3000],
        "candidates": found[:80], "screenshot": f"{output_prefix}.png",
        "html": f"{output_prefix}.html", "state": f"state/xhs_auth_{account}.json",
    }


def inspect_search(query, account, output_prefix):
    config = load_json(ROOT / "config/discovery.json", {})
    storage = ROOT / "secrets/xhs" / f"{account}.json"
    if not storage.exists():
        raise SystemExit(f"缺少登录态：{storage}")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            context = browser.new_context(storage_state=str(storage))
            page = context.new_page()
            page.goto(config["search_url_template"].format(query=quote(query)), wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(10000)
            page.mouse.wheel(0, 2500)
            page.wait_for_timeout(5000)
            first = None
            href = None
            links = page.locator("a[href*='/explore/']")
            for index in range(min(links.count(), 30)):
                candidate = links.nth(index)
                value = candidate.get_attribute("href", timeout=2000)
                if value and note_id_from_url(value) and candidate.is_visible():
                    first = candidate
                    href = value
                    break
            if first is None:
                result = describe(page, output_prefix + "_search", account)
                result["error"] = "no_visible_note_link"
                return result
            try:
                with context.expect_page(timeout=5000) as opened:
                    first.click(timeout=5000)
                detail = opened.value
            except Exception:
                first.click(timeout=5000)
                detail = page
            detail.wait_for_load_state("domcontentloaded", timeout=30000)
            detail.wait_for_timeout(10000)
            result = describe(detail, output_prefix, account)
            result["clicked_href"] = href
            return result
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description="只读诊断小红书帖子详情选择器")
    parser.add_argument("url", nargs="?")
    parser.add_argument("--query", help="从搜索结果点击第一条帖子")
    parser.add_argument("--account", default="primary")
    parser.add_argument("--output", default="state/xhs_inspect")
    args = parser.parse_args()
    if args.query:
        result = inspect_search(args.query, args.account, args.output)
    elif args.url:
        result = inspect(args.url, args.account, args.output)
    else:
        parser.error("需要提供 URL 或 --query")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
