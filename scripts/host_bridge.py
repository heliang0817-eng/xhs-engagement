import argparse
import json
from datetime import date, datetime
from pathlib import Path

from comment_generator import build_prompt as build_comment_prompt, select_product_point
from discover import discover_prepared, prefilter_posts, prune_history
from lib.config import load_product_config
from lib.state import load_json, save_json
from media_text import apply_media_results, media_requests, save_media_results
from semantic import build_prompt as build_semantic_prompt, resolve_semantic

ROOT = Path(__file__).resolve().parents[1]


def load_media_results(args):
    path = ROOT / getattr(args, "media_file", "data/host_media.local.json")
    return load_json(path, {}) if path.exists() else {}


def prepare(input_path, run_date, media_results=None):
    config = load_json(ROOT / "config/keywords.json", {})
    seen = set(load_json(ROOT / "state/seen_posts.json", []))
    decisions = load_json(ROOT / "state/post_decisions.json", {})
    history = prune_history(load_json(ROOT / "state/post_history.json", []), run_date, config)
    posts = load_json(ROOT / input_path, [])
    posts, _ = apply_media_results(posts, media_results)
    prepared, _ = prefilter_posts(posts, config, seen, run_date, history, decisions)
    return prepared, config


def load_local_transcripts():
    path = ROOT / "state/media_transcripts.json"
    return load_json(path, {}) if path.exists() else {}


def media_requests_stage(args, run_date):
    posts = load_json(ROOT / args.input, [])
    transcripts = load_local_transcripts()
    requests = media_requests(posts, transcripts)
    with_video = sum(1 for item in requests if item.get("local_understanding"))
    save_media_results(ROOT / args.output, posts, load_media_results(args), transcripts)
    return {
        "stage": "media", "requests": len(requests),
        "with_local_transcript": with_video,
        "output": args.output,
        "next": "写回 data/host_media.local.json 后执行 host_bridge.py semantic；视频帖先运行 video_understanding.py 生成语音转写与关键帧",
    }


def semantic_requests(args, run_date):
    prepared, _ = prepare(args.input, run_date, load_media_results(args))
    requests = [{"post_id": str(post["id"]), "prompt": build_semantic_prompt(post)} for post in prepared]
    save_json(ROOT / args.output, {
        "date": args.date, "stage": "semantic", "provider": "host_ai",
        "instructions": "由当前宿主 AI 逐项执行 prompt；结果写回 host_semantic.local.json，格式为 post_id 到 prompt 所述 JSON 对象的映射。不要修改原文证据。",
        "requests": requests,
    })
    return {"stage": "semantic", "requests": len(requests), "output": args.output, "next": "写回 data/host_semantic.local.json 后执行 host_bridge.py comments"}


def comment_requests(args, run_date):
    prepared, config = prepare(args.input, run_date, load_media_results(args))
    semantic, metadata = resolve_semantic(prepared, "host", args.semantic_file)
    selected, _ = discover_prepared(prepared, config, semantic, semantic_metadata=metadata)
    product = load_product_config(ROOT)
    content = load_json(ROOT / "config/content_strategy.json", {})
    requests, skipped = [], []
    for post in selected:
        point = select_product_point(post, product, content)
        if not point:
            skipped.append({"post_id": str(post["id"]), "reason": "no_matching_product_point"})
            continue
        requests.append({
            "post_id": str(post["id"]), "point_id": point["id"],
            "prompt": build_comment_prompt(post, point, product, content),
        })
    save_json(ROOT / args.output, {
        "date": args.date, "stage": "comments", "provider": "host_ai",
        "instructions": "由当前宿主 AI 逐项执行 prompt；结果写回 host_comments.local.json，格式为 post_id 到 prompt 所述 JSON 对象的映射。三条评论及逐字证据均须保留。",
        "semantic_metadata": metadata, "requests": requests, "skipped": skipped,
    })
    return {"stage": "comments", "requests": len(requests), "skipped": skipped, "output": args.output, "next": "写回 data/host_comments.local.json 后运行 run_daily.py 的 host 模式"}


def main():
    parser = argparse.ArgumentParser(description="为宿主 AI 导出媒体理解、语义分析、评论生成三阶段结构化请求；本脚本不调用模型，也不写每日批次状态")
    parser.add_argument("stage", choices=["media", "semantic", "comments"])
    parser.add_argument("--input", required=True, help="真实采集或人工导出的帖子 JSON")
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--semantic-file", default="data/host_semantic.local.json")
    parser.add_argument("--media-file", default="data/host_media.local.json", help="宿主 AI 媒体理解结果")
    parser.add_argument("--output", help="请求文件；默认按阶段写入 data/host_*_requests.local.json")
    args = parser.parse_args()
    run_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    args.output = args.output or f"data/host_{args.stage}_requests.local.json"
    if args.stage == "media":
        result = media_requests_stage(args, run_date)
    elif args.stage == "semantic":
        result = semantic_requests(args, run_date)
    else:
        result = comment_requests(args, run_date)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
