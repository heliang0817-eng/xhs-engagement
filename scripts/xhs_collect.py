import argparse
import json
import random
import re
import time as time_module
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import Request, urlopen

from discover import strip_date_prefix
from lib.state import load_json, save_json
from xhs_auth import author_id_from_url

ROOT = Path(__file__).resolve().parents[1]
COMMENT_PATTERN = re.compile(r"(\d+(?:\.\d+)?\s*万?)\s*条评论|评论\s*(\d+(?:\.\d+)?\s*万?)")


class CollectionBlocked(RuntimeError):
    pass


def note_id_from_url(url):
    match = re.search(r"/(?:search_result|explore)/([0-9a-zA-Z]+)", url or "")
    return match.group(1) if match else None


def normalize_image_urls(values):
    images = []
    for value in values or []:
        if not isinstance(value, str):
            continue
        url = urljoin("https://www.xiaohongshu.com", value.strip())
        if url.startswith("https://") and url not in images:
            images.append(url)
        if len(images) >= 9:
            break
    return images


def normalize_note(metadata, url, query, collected_at):
    note_id = note_id_from_url(url)
    if not note_id:
        raise ValueError("unsupported note URL")
    title = (metadata.get("title") or "").strip()
    content = (metadata.get("content") or "").strip()
    if not title and not content:
        raise ValueError("empty note title and content")
    image_urls = normalize_image_urls(metadata.get("image_urls"))
    video_url = (metadata.get("video_url") or "").strip()
    frame_urls = normalize_image_urls(metadata.get("frame_urls"))
    media_type = (metadata.get("media_type") or "").strip().lower()
    if media_type not in {"image", "video", "unknown"}:
        media_type = "video" if video_url else "image" if image_urls else "unknown"
    local_media_paths = [
        str(item) for item in (metadata.get("local_media_paths") or [])
        if isinstance(item, str) and item
    ]
    return {
        "id": note_id,
        "title": title or content[:50],
        "content": content,
        "published_at": strip_date_prefix(metadata.get("published_at") or ""),
        "published_at_source": (metadata.get("published_at_source") or "unknown").strip(),
        "author_id": (metadata.get("author_id") or "").strip() or None,
        "author": (metadata.get("author") or "").strip() or "unknown",
        "sort_tab": (metadata.get("sort_tab") or "").strip() or None,
        "url": url,
        "canonical_url": f"https://www.xiaohongshu.com/explore/{note_id}",
        "media_type": media_type,
        "image_urls": image_urls,
        "video_url": video_url or None,
        "frame_urls": frame_urls,
        "local_media_paths": local_media_paths,
        "media_status": "available" if (image_urls or video_url or frame_urls) else "not_collected",
        "comment_count": metadata.get("comment_count"),
        "marketing_comment_count": None,
        "source_query": query,
        "collected_at": collected_at,
        "collection_method": "playwright_public_page",
    }


def find_comment_count(text):
    match = COMMENT_PATTERN.search(text or "")
    if not match:
        return None
    return next((value.replace(" ", "") for value in match.groups() if value), None)


def check_page_risk(content, config):
    for word in config.get("risk_words", []):
        if word in content:
            raise CollectionBlocked(f"risk_or_verification_page:{word}")


def read_selectors(page, selectors):
    for selector in selectors:
        locator = page.locator(selector).first
        if locator.count() == 0:
            continue
        value = locator.get_attribute("content") if selector.startswith("meta[") else locator.inner_text()
        if value and value.strip():
            return value.strip()
    return ""


def read_attribute_selectors(page, selectors, attribute):
    for selector in selectors:
        locator = page.locator(selector).first
        if locator.count() == 0:
            continue
        value = locator.get_attribute(attribute)
        if value and value.strip():
            return value.strip()
    return ""


def find_date_published(html):
    for raw in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S):
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        for item in data if isinstance(data, list) else [data]:
            if not isinstance(item, dict):
                continue
            for key in ("datePublished", "uploadDate"):
                value = item.get(key)
                if isinstance(value, str) and len(value) >= 10:
                    return value[:10]
    return None


def read_image_urls(page, selectors):
    values = []
    for selector in selectors:
        locator = page.locator(selector)
        attribute = "content" if selector.startswith("meta[") else "src"
        for index in range(min(locator.count(), 18)):
            value = locator.nth(index).get_attribute(attribute)
            if value:
                values.append(value)
    return normalize_image_urls(values)


def read_video_media(page, selectors):
    """Read video URL and poster/frame URLs without guessing from page text."""
    video_url, frame_urls = "", []
    for selector in selectors.get("note_videos", []):
        locator = page.locator(selector)
        for index in range(min(locator.count(), 4)):
            node = locator.nth(index)
            for attribute in ("src", "content", "data-src"):
                try:
                    value = node.get_attribute(attribute)
                except Exception:
                    value = None
                if value and value.startswith(("http://", "https://", "//")):
                    video_url = urljoin("https://www.xiaohongshu.com", value.strip())
                    break
            if video_url:
                break
        if video_url:
            break
    for selector in selectors.get("note_video_frames", []):
        locator = page.locator(selector)
        attribute = "content" if selector.startswith("meta[") else "poster" if "video" in selector and "poster" in selector else "src"
        for index in range(min(locator.count(), 6)):
            try:
                value = locator.nth(index).get_attribute(attribute)
            except Exception:
                value = None
            if value:
                frame_urls.append(value)
    return video_url, normalize_image_urls(frame_urls)


def detect_media_type(page, html, image_urls, video_url):
    """Prefer an actual video element/source; otherwise treat available images as image post."""
    try:
        if page.locator("video").count() > 0 or page.locator("meta[property='og:video']").count() > 0:
            return "video"
    except Exception:
        pass
    if video_url or re.search(r"<video\b|property=[\"']og:video[\"']", html or "", re.I):
        return "video"
    if image_urls:
        return "image"
    return "unknown"


def download_media_files(page, urls, note_id):
    """Best-effort local copies for host-AI inspection; never blocks collection on failure."""
    paths = []
    if not urls:
        return paths
    directory = ROOT / "state/media" / re.sub(r"[^0-9a-zA-Z_-]", "", note_id)[:80]
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return paths
    for index, url in enumerate(urls[:12]):
        suffix = Path(urlsplit(url).path).suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".m3u8"}:
            suffix = ".bin"
        target = directory / f"{index + 1:02d}{suffix}"
        data = b""
        try:
            response = page.request.get(url, headers={"Referer": "https://www.xiaohongshu.com/"}, timeout=15000)
            if response.ok:
                data = response.body()
        except Exception:
            data = b""
        if not data:
            try:
                request = Request(url, headers={
                    "Referer": "https://www.xiaohongshu.com/",
                    "User-Agent": "Mozilla/5.0",
                })
                with urlopen(request, timeout=120) as response:
                    data = response.read()
            except Exception:
                continue
        if data:
            target.write_bytes(data)
            paths.append(str(target.relative_to(ROOT)))
    return paths


def collect_links(page, selector, base_url, limit):
    locator = page.locator(selector)
    seen = {}
    for index in range(min(locator.count(), limit * 10)):
        node = locator.nth(index)
        try:
            if not node.is_visible():
                continue
        except Exception:
            pass
        href = node.get_attribute("href")
        if not href:
            continue
        url = urljoin(base_url, href)
        note_id = note_id_from_url(url)
        if not note_id:
            continue
        has_token = "xsec_token=" in url
        previous = seen.get(note_id)
        if previous is None or (has_token and "xsec_token=" not in previous):
            seen[note_id] = url
        if len(seen) >= limit:
            break
    return list(seen.values())[:limit]


def collect_card_dates(page, card_selector, date_selector, base_url, limit):
    """Read each search card's visible relative date, keyed by note id.

    These dates come from the note card itself (e.g. "07-04", "3天前") and are
    a reliable freshness signal; they never fall back to page-wide text guessing.
    """
    dates = {}
    cards = page.locator(card_selector)
    for index in range(min(cards.count(), limit * 3)):
        card = cards.nth(index)
        link = card.locator("a[href]")
        href = ""
        for link_index in range(min(link.count(), 3)):
            candidate = link.nth(link_index).get_attribute("href") or ""
            if note_id_from_url(urljoin(base_url, candidate)):
                href = candidate
                break
        if not href:
            continue
        note_id = note_id_from_url(urljoin(base_url, href))
        date_text = ""
        date_node = card.locator(date_selector)
        for date_index in range(min(date_node.count(), 2)):
            value = (date_node.nth(date_index).inner_text() or "").strip()
            if value:
                date_text = value
                break
        if date_text and note_id not in dates:
            dates[note_id] = date_text
    return dates


def parse_card_age_days(text, today=None):
    """把搜索卡片的相对时间文本解析为帖龄天数；无法解析返回 None（宁多勿漏）。

    支持完整日期（YYYY-MM-DD）、月-日（MM-DD，按最近可能年份解释）、
    今天/昨天/N天前/N周前/半个月前/N个月前/N年前。MM-DD 歧义时取最近一年，
    即往「更老」解释——宁可多拒一天也不能把旧帖当成 30 天内的候选。
    """
    if not text:
        return None
    text = str(text).strip()
    today = today or datetime.now().date()
    match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if match:
        try:
            return max(0, (today - date(int(match.group(1)), int(match.group(2)), int(match.group(3)))).days)
        except ValueError:
            return None
    match = re.fullmatch(r"(\d{1,2})-(\d{1,2})", text)
    if match:
        try:
            pub = date(today.year, int(match.group(1)), int(match.group(2)))
        except ValueError:
            return None
        if (today - pub).days < 0:
            pub = pub.replace(year=today.year - 1)
        return (today - pub).days
    if re.fullmatch(r"(今天|刚刚|刚刚发布|\d+\s*小时前|\d+\s*分钟前)", text):
        return 0
    if "昨天" in text or "昨日" in text:
        return 1
    if "前天" in text:
        return 2
    if "半个月" in text:
        return 15
    match = re.search(r"(\d+)\s*天前", text)
    if match:
        return int(match.group(1))
    match = re.search(r"(\d+)\s*周前", text)
    if match:
        return int(match.group(1)) * 7
    match = re.search(r"(\d+)\s*个月前", text)
    if match:
        return int(match.group(1)) * 30
    match = re.search(r"(\d+)\s*年前", text)
    if match:
        return int(match.group(1)) * 365
    return None


def normalize_channels(queries):
    """兼容两种配置：平面检索词列表（全部走综合通道）与 query_channels 结构。"""
    if queries and isinstance(queries[0], dict):
        return [(str(channel.get("tab", "general")), list(channel.get("queries", []))) for channel in queries]
    return [("general", list(queries))]


def finalize_collection_metadata(metadata, collected_count):
    has_issues = bool(metadata.get("errors") or metadata.get("warnings"))
    if metadata.get("status") not in {"blocked", "failed"}:
        if collected_count == 0 and has_issues:
            metadata["status"] = "failed"
            metadata["failure_reason"] = "empty_with_collection_errors"
        elif has_issues:
            metadata["status"] = "completed_partial"
    metadata["collected_count"] = collected_count
    metadata["retryable"] = metadata["status"] in {"failed", "blocked"}
    return metadata


def collect_posts(config, queries, account=None, headless=False):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("可选依赖缺失：pip install playwright && playwright install chromium") from exc

    posts = {}
    metadata = {"status": "completed", "queries": normalize_channels(queries), "errors": [], "warnings": []}
    storage_state = None
    if account:
        storage_path = ROOT / "secrets/xhs" / f"{account}.json"
        if not storage_path.exists():
            raise RuntimeError("登录态不存在，先运行 xhs_auth.py 由本人扫码登录")
        storage_state = str(storage_path)
    interval = max(1, int(config.get("request_interval_seconds", 3))) * 1000
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context_kwargs = {"storage_state": storage_state} if storage_state else {}
        context = browser.new_context(**context_kwargs)
        search_page = context.new_page()
        detail_page = context.new_page()
        try:
            channels = normalize_channels(queries)
            cooldown = config.get("query_cooldown_seconds", [20, 40])
            max_age = int(config.get("card_max_age_days", 35))
            card_prefilter = {}
            processed = 0
            for tab, channel_queries in channels:
                for query in channel_queries:
                    if metadata["status"] == "blocked":
                        break
                    if processed:
                        time_module.sleep(random.randint(int(cooldown[0]), int(cooldown[-1])))
                    processed += 1
                    search_url = config["search_url_template"].format(query=quote(query))
                    search_page.goto(search_url, wait_until="domcontentloaded", timeout=config.get("page_timeout_ms", 30000))
                    search_page.wait_for_timeout(interval)
                    # 实测 web 端搜索页只有「全部/图文/视频/用户」tab，无「最新」排序；
                    # sort=time / filter=time 等 URL 参数也被忽略。若将来出现可用排序 tab，
                    # 在 config.search_sort_tab_latest 配置选择器即可启用点击。
                    if tab == "latest" and config.get("search_sort_tab_latest"):
                        clicked = False
                        for selector in config["search_sort_tab_latest"]:
                            try:
                                search_page.locator(selector).first.click(timeout=5000)
                                clicked = True
                                search_page.wait_for_timeout(interval * 2)
                                break
                            except Exception:
                                continue
                        if not clicked:
                            metadata["warnings"].append({"query": query, "warning": "sort_tab_latest_click_failed"})
                    content = search_page.content()
                    check_page_risk(content, config)
                    links = []
                    for _ in range(max(1, int(config.get("scroll_rounds", 3)))):
                        for url in collect_links(
                            search_page, config["selectors"]["note_links"],
                            config.get("base_url", "https://www.xiaohongshu.com"),
                            int(config.get("max_notes_per_query", 10)),
                        ):
                            if url not in links:
                                links.append(url)
                        if len(links) >= int(config.get("max_notes_per_query", 10)):
                            break
                        search_page.mouse.wheel(0, 2500)
                        search_page.wait_for_timeout(interval)
                    if not links:
                        if any(word in content for word in config.get("auth_words", [])):
                            metadata["status"] = "blocked"
                            metadata["errors"].append({"query": query, "error": "login_required"})
                            break
                        metadata["warnings"].append({"query": query, "warning": "no_note_links_check_results_or_selectors"})
                    card_dates = collect_card_dates(
                        search_page,
                        config["selectors"].get("note_cards", ["section.note-item"])[0],
                        config["selectors"].get("note_card_dates", [".time"])[0],
                        config.get("base_url", "https://www.xiaohongshu.com"),
                        int(config.get("max_notes_per_query", 10)),
                    )
                    # 卡片级时间预筛：超龄帖不进详情页，省请求且降低风控暴露。
                    fresh_links, skipped_stale = [], 0
                    for url in links:
                        note_id = note_id_from_url(url)
                        card_age = parse_card_age_days(card_dates.get(note_id, ""))
                        if note_id not in posts and card_age is not None and card_age > max_age:
                            skipped_stale += 1
                            continue
                        fresh_links.append(url)
                    card_prefilter[query] = {"tab": tab, "collected": len(links), "skipped_stale": skipped_stale}
                    for url in fresh_links:
                        note_id = note_id_from_url(url)
                        if note_id in posts:
                            continue
                        try:
                            detail_page.goto(url, wait_until="domcontentloaded", timeout=config.get("page_timeout_ms", 30000))
                            detail_page.wait_for_timeout(interval)
                            page_content = detail_page.content()
                            check_page_risk(page_content, config)
                            body_text = detail_page.locator("body").inner_text()[:200000]
                            collected_at = datetime.now().isoformat()
                            raw = {key: read_selectors(detail_page, config["selectors"].get(key, [])) for key in ("title", "content", "published_at", "author")}
                            author_profile_url = read_attribute_selectors(
                                detail_page, config["selectors"].get("author_profile_links", []), "href",
                            )
                            raw["author_id"] = author_id_from_url(urljoin(config.get("base_url", "https://www.xiaohongshu.com"), author_profile_url))
                            raw["sort_tab"] = tab
                            json_ld_date = find_date_published(page_content)
                            # 实测小红书详情页 JSON-LD 的 datePublished 返回页面渲染时间，
                            # 全部等于抓取当天，不能作为发布日期；搜索卡片的相对时间才是官方
                            # 渲染的帖子日期，因此卡片优先，JSON-LD 仅作回退并降级置信度。
                            if card_dates.get(note_id):
                                raw["published_at"], raw["published_at_source"] = card_dates[note_id], "search_card"
                            elif json_ld_date:
                                raw["published_at"], raw["published_at_source"] = json_ld_date, "json_ld"
                            elif raw["published_at"]:
                                raw["published_at_source"] = "detail_page"
                            else:
                                # 硬规则：日期不可验证时不允许用整页正文盲猜；
                                # 保留空值，由 discover 侧拒绝（published_date_unverifiable）。
                                raw["published_at"], raw["published_at_source"] = "", "unknown"
                            raw["comment_count"] = find_comment_count(body_text)
                            raw["image_urls"] = read_image_urls(detail_page, config["selectors"].get("note_images", []))
                            raw["video_url"], raw["frame_urls"] = read_video_media(detail_page, config["selectors"])
                            raw["media_type"] = detect_media_type(
                                detail_page, page_content, raw["image_urls"], raw["video_url"],
                            )
                            media_urls = (
                                [raw["video_url"]] + raw["frame_urls"] + raw["image_urls"]
                                if raw["video_url"] else raw["image_urls"] + raw["frame_urls"]
                            )
                            raw["local_media_paths"] = download_media_files(detail_page, media_urls, note_id)
                            video_files = [
                                path for path in raw["local_media_paths"]
                                if Path(path).suffix.lower() in {".mp4", ".mov", ".m3u8"}
                            ]
                            if raw["media_type"] == "video" and not video_files:
                                metadata["warnings"].append({
                                    "query": query, "url": url, "warning": "video_media_not_downloaded",
                                })
                            posts[note_id] = normalize_note(raw, url, query, collected_at)
                        except CollectionBlocked as exc:
                            metadata["status"] = "blocked"
                            metadata["errors"].append({"query": query, "url": url, "error": str(exc)})
                            break
                        except Exception as exc:
                            metadata["errors"].append({"query": query, "url": url, "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
        except CollectionBlocked as exc:
            metadata["status"] = "blocked"
            metadata["errors"].append({"error": str(exc)})
        except Exception as exc:
            metadata["status"] = "failed"
            metadata["errors"].append({"error": f"{type(exc).__name__}: {str(exc)[:300]}"})
        finally:
            browser.close()
    metadata["card_prefilter"] = card_prefilter
    metadata = finalize_collection_metadata(metadata, len(posts))
    return list(posts.values()), metadata


def main():
    parser = argparse.ArgumentParser(description="可选 Playwright 公开页面采集；不绕过登录、验证码或访问限制")
    parser.add_argument("--output", default="data/collected_posts.json")
    parser.add_argument("--query", action="append", help="可重复传入；默认读取 config/discovery.json")
    parser.add_argument("--account", help="复用 xhs_auth.py 保存的本地登录态；不传则使用无登录公开页面")
    parser.add_argument("--headless", action="store_true", help="仅在页面与账号已实测后使用")
    parser.add_argument("--max-notes", type=int, help="本次最多读取的详情页数；首次验收建议 1")
    parser.add_argument("--scroll-rounds", type=int, help="每个搜索词的滚动轮数；首次验收建议 1")
    parser.add_argument("--interval", type=int, help="页面读取间隔秒数，最低 1 秒")
    args = parser.parse_args()
    config = load_json(ROOT / "config/discovery.json", {})
    for name, value in (("max_notes_per_query", args.max_notes), ("scroll_rounds", args.scroll_rounds), ("request_interval_seconds", args.interval)):
        if value is not None:
            if value <= 0:
                raise SystemExit("--max-notes、--scroll-rounds 和 --interval 必须是正整数")
            config[name] = value
    queries = args.query or config.get("query_channels") or config.get("queries", [])
    if not queries:
        raise SystemExit("至少提供一个搜索词")
    posts, metadata = collect_posts(config, queries, args.account, args.headless)
    output = ROOT / args.output
    save_json(output, posts)
    save_json(output.with_suffix(".meta.json"), metadata)
    print(json.dumps({"output": args.output, "collected": len(posts), **metadata}, ensure_ascii=False))
    if not posts and metadata.get("status") in {"failed", "blocked"}:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
