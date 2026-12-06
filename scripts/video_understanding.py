"""Local video understanding: whisper speech transcription + keyframe sampling.

Deterministic, fully local pipeline (no cloud API):
  video file -> ffmpeg audio track -> faster-whisper transcript
             -> ffmpeg uniform keyframes -> frame images for host AI

Output is a JSON map of post_id -> understanding result, consumed by
host_bridge.py media stage; the host AI merges transcript + frames into
media_text. Never fabricates: failures are recorded as limitations.
"""
import argparse
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from lib.state import load_json, save_json

VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm"}
DURATION_PATTERN = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2})\.(\d+)")


class VideoUnderstandingError(RuntimeError):
    pass


def ffmpeg_exe():
    try:
        import imageio_ffmpeg
    except ImportError as exc:
        raise VideoUnderstandingError(
            "imageio_ffmpeg 未安装：python3 -m pip install --user imageio-ffmpeg"
        ) from exc
    return imageio_ffmpeg.get_ffmpeg_exe()


def run_ffmpeg(args, timeout=180):
    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", *args]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise VideoUnderstandingError(f"ffmpeg failed: {result.stderr.strip()[:300]}")
    return result


def probe_duration(video_path):
    """Read container duration from ffmpeg stderr; returns seconds or None."""
    cmd = [ffmpeg_exe(), "-hide_banner", "-i", str(video_path)]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    match = DURATION_PATTERN.search(result.stderr or "")
    if not match:
        return None
    hours, minutes, seconds, fraction = match.groups()
    total = int(hours) * 3600 + int(minutes) * 60 + int(seconds) + float(f"0.{fraction}")
    return total if total > 0 else None


def extract_audio(video_path, wav_path, timeout=180):
    wav_path = Path(wav_path)
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(["-y", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", str(wav_path)], timeout)
    if not wav_path.exists() or wav_path.stat().st_size < 1024:
        raise VideoUnderstandingError("audio track missing or near-empty")
    return wav_path


def transcribe_audio(wav_path, model_size="small", language="zh"):
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise VideoUnderstandingError(
            "faster_whisper 未安装：python3 -m pip install --user faster-whisper"
        ) from exc
    # 本地已预下载的模型优先，避免运行时访问 HuggingFace；
    # 缺失时回退模型名（由 huggingface_hub 下载）。
    local_model = ROOT / "state/whisper" / f"faster-whisper-{model_size}"
    source = str(local_model) if (local_model / "model.bin").exists() else model_size
    # int8 on Apple Silicon CPU; compute_type keeps memory modest.
    model = WhisperModel(source, device="cpu", compute_type="int8")
    # 引导 Whisper 输出简体中文（默认倾向输出繁体）；vad_filter 跳过静音段。
    segments, info = model.transcribe(
        str(wav_path), language=language, vad_filter=True,
        initial_prompt="以下是普通话的简体中文口播内容。",
    )
    parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
    return "".join(parts) if parts else ""


def sample_keyframes(video_path, out_dir, count=6, timeout=180):
    duration = probe_duration(video_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    count = max(1, int(count))
    if duration:
        stamps = [duration * (index + 0.5) / count for index in range(count)]
    else:
        stamps = [index * 2 for index in range(count)]
    frames = []
    for index, stamp in enumerate(stamps):
        target = out_dir / f"frame_{index:02d}.jpg"
        try:
            run_ffmpeg([
                "-y", "-ss", f"{stamp:.2f}", "-i", str(video_path),
                "-frames:v", "1", "-q:v", "3", str(target),
            ], timeout)
        except VideoUnderstandingError:
            continue
        if target.exists() and target.stat().st_size > 0:
            frames.append(str(target))
    return frames


def find_video_file(post, media_root):
    for path in post.get("local_media_paths") or []:
        suffix = Path(str(path)).suffix.lower()
        if suffix in VIDEO_SUFFIXES:
            candidate = Path(path)
            if not candidate.is_absolute():
                candidate = ROOT / candidate
            if candidate.exists():
                return candidate
    return None


def understand_video(video_path, out_dir, settings):
    result = {"video_file": str(video_path), "limitations": [], "keyframes": [], "transcript": ""}
    try:
        wav_path = Path(out_dir) / "audio_16k.wav"
        extract_audio(video_path, wav_path)
        transcript = transcribe_audio(
            wav_path,
            model_size=settings.get("transcribe_model", "small"),
            language=settings.get("language", "zh"),
        )
        if transcript:
            result["transcript"] = transcript[:4000]
            result["transcript_model"] = settings.get("transcribe_model", "small")
        else:
            result["limitations"].append("speech_transcription_empty")
        wav_path.unlink(missing_ok=True)
    except VideoUnderstandingError as exc:
        result["limitations"].append(f"speech_transcription_failed:{str(exc)[:120]}")
    try:
        result["keyframes"] = sample_keyframes(
            video_path, Path(out_dir) / "keyframes",
            count=settings.get("keyframe_count", 6),
        )
        if not result["keyframes"]:
            result["limitations"].append("keyframes_unavailable")
    except VideoUnderstandingError as exc:
        result["limitations"].append(f"keyframes_failed:{str(exc)[:120]}")
    return result


def video_posts(posts):
    for post in posts:
        if not isinstance(post, dict):
            continue
        if str(post.get("media_type") or "").strip().lower() != "video":
            continue
        if find_video_file(post, ROOT / "state/media") is None:
            continue
        yield post


def process_posts(posts, media_root, settings, force=False):
    results, errors, processed, skipped = {}, [], 0, 0
    for post in video_posts(posts):
        post_id = str(post.get("id", ""))
        out_dir = Path(media_root) / post_id / "understanding"
        marker = out_dir / "video_understanding.json"
        if marker.exists() and not force:
            results[post_id] = load_json(marker, {})
            skipped += 1
            continue
        video_path = find_video_file(post, media_root)
        try:
            item = understand_video(video_path, out_dir, settings)
        except (VideoUnderstandingError, OSError, subprocess.SubprocessError) as exc:
            errors.append({"id": post_id, "error": str(exc)[:200]})
            continue
        item["generated_at"] = datetime.now().isoformat()
        save_json(marker, item)
        results[post_id] = item
        processed += 1
    return results, {"processed": processed, "cached": skipped, "errors": errors}


def main():
    parser = argparse.ArgumentParser(
        description="本地视频理解：Whisper 语音转写 + ffmpeg 关键帧采样；不调用云端 API"
    )
    parser.add_argument("--input", required=True, help="采集帖子 JSON（与 host_bridge --input 一致）")
    parser.add_argument("--output", default="state/media_transcripts.json")
    parser.add_argument("--media-root", default="state/media")
    parser.add_argument("--force", action="store_true", help="忽略缓存重新处理")
    args = parser.parse_args()

    config = load_json(ROOT / "config/discovery.json", {})
    settings = config.get("video_understanding") or {}
    posts = load_json(ROOT / args.input, [])
    results, summary = process_posts(posts, ROOT / args.media_root, settings, force=args.force)
    existing = load_json(ROOT / args.output, {})
    merged = dict(existing)
    merged.update(results)
    save_json(ROOT / args.output, merged)
    print(json.dumps({
        "output": args.output,
        "video_posts": summary["processed"] + summary["cached"],
        "processed": summary["processed"],
        "cached": summary["cached"],
        "errors": summary["errors"],
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
