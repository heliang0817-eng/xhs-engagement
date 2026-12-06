import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

from lib.state import FileLockError, append_jsonl, file_lock, load_json, save_json
from report import write_default_report

ROOT = Path(__file__).resolve().parents[1]


def load_env_file(path):
    path = Path(path)
    if not path.exists():
        return []
    loaded = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", line)
        if not match:
            continue
        key, value = match.groups()
        if key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ[key] = value
        loaded.append(key)
    return loaded


def parse_step_payload(stdout):
    for line in reversed(stdout.strip().splitlines()):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def run_step(name, command, env, timeout):
    process = subprocess.Popen(
        command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, start_new_session=os.name != "nt",
    )
    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        if os.name != "nt":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            if os.name != "nt":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            stdout, stderr = process.communicate()
    result = {
        "name": name,
        "command": command,
        "exit_code": process.returncode,
        "timed_out": timed_out,
        "payload": parse_step_payload(stdout),
    }
    if timed_out or process.returncode:
        result["stdout_tail"] = stdout[-1200:]
        result["stderr_tail"] = stderr[-1200:]
    return result


def notify_local(title, message):
    try:
        if sys.platform == "darwin" and shutil.which("osascript"):
            clean_title = title.replace("\\", "\\\\").replace('"', '\\"')
            clean_message = message.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
            script = f'display notification "{clean_message}" with title "{clean_title}"'
            subprocess.run(["osascript", "-e", script], timeout=5, check=False, capture_output=True)
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", title, message], timeout=5, check=False, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def build_commands(args):
    discovery = [sys.executable, str(ROOT / "scripts/run_daily.py"), "--date", args.date]
    if args.sample:
        discovery += ["--sample", "--semantic-mode", "file", "--content-mode", "file"]
    else:
        semantic_mode = "host" if args.host else "auto"
        content_mode = "host" if args.host else "auto"
        discovery += ["--semantic-mode", semantic_mode, "--content-mode", content_mode]
        if args.host:
            discovery += ["--semantic-file", args.semantic_file, "--content-file", args.content_file]
        if args.input:
            discovery += ["--input", args.input]
        else:
            discovery += ["--collect", "--collect-account", args.collect_account]
    sending = None
    if args.full_auto:
        sending = [
            sys.executable, str(ROOT / "scripts/send_comments.py"),
            "--drafts", f"out/{args.date}-drafts.json", "--mode", "browser",
            "--full-auto", "--confirm", "--limit", str(args.limit),
        ]
    return discovery, sending


def execute(args):
    load_env_file(ROOT / ".env")
    try:
        with file_lock(ROOT / "state/daily_job.lock", blocking=False):
            started = datetime.now()
            state = {
                "date": args.date, "mode": "full_auto" if args.full_auto else "draft_only",
                "status": "running", "started_at": started.isoformat(), "steps": [],
                "report": f"out/{args.date}-report.md",
            }
            save_json(ROOT / "state/daily_job_last.json", state)

            def finish(status, exit_code, notify=False):
                state["status"] = status
                state["exit_code"] = exit_code
                state["finished_at"] = datetime.now().isoformat()
                save_json(ROOT / "state/daily_job_last.json", state)
                append_jsonl(ROOT / "state/daily_job_runs.jsonl", state)
                if notify:
                    notify_local("TappReading 每日任务", f"{args.date}：{status}；请查看 {state['report']}")
                print(json.dumps(state, ensure_ascii=False))
                return exit_code

            try:
                if args.full_auto and not args.host and not (
                    os.environ.get("CONTENT_API_KEY") or os.environ.get("SEMANTIC_API_KEY")
                ):
                    raise RuntimeError("独立全自动模式缺少 CONTENT_API_KEY；也可配置可复用的 SEMANTIC_API_KEY，或由宿主 AI 先提供结构化结果")
                discovery_command, sending_command = build_commands(args)
                discovery = run_step("discover_and_draft", discovery_command, os.environ.copy(), args.timeout)
                state["steps"].append(discovery)
                save_json(ROOT / "state/daily_job_last.json", state)
                if discovery["timed_out"] or discovery["exit_code"]:
                    exit_code = discovery["exit_code"] if discovery["exit_code"] > 0 else 5
                    return finish("collection_or_generation_failed", exit_code, True)
                if sending_command:
                    sending = run_step("full_auto_send", sending_command, os.environ.copy(), args.timeout)
                    state["steps"].append(sending)
                    save_json(ROOT / "state/daily_job_last.json", state)
                    write_default_report(args.date)
                    if sending["exit_code"] == 4:
                        return finish("submission_unknown_requires_reconciliation", 4, True)
                    if sending["timed_out"] or sending["exit_code"]:
                        exit_code = 5 if sending["timed_out"] else sending["exit_code"]
                        return finish("send_timeout" if sending["timed_out"] else "send_failed_or_blocked", exit_code, True)
                    payload = sending.get("payload") or {}
                    if payload.get("submitted_unverified"):
                        return finish("submitted_unverified_requires_confirmation", 0, True)
                else:
                    write_default_report(args.date)
                    drafts = load_json(ROOT / f"out/{args.date}-drafts.json", {}).get("drafts", [])
                    pending = sum(item.get("status") in {"pending_review", "needs_copy_edit", "approved"} for item in drafts)
                    state["pending_review"] = pending
                    return finish("awaiting_review" if pending else "completed", 0)
                return finish("completed", 0)
            except Exception as exc:
                state["error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
                return finish("failed", 5, True)
    except FileLockError:
        print(json.dumps({"date": args.date, "status": "already_running", "exit_code": 0}, ensure_ascii=False))
        return 0


def main():
    parser = argparse.ArgumentParser(description="本机每日任务：采集生成草稿，可选显式全自动发送，并刷新日报")
    parser.add_argument("--date", default=date.today().isoformat())
    parser.add_argument("--input", help="人工导出帖子 JSON；省略时真实采集")
    parser.add_argument("--collect-account", default="main")
    parser.add_argument("--sample", action="store_true", help="合成 dry-run 演示，不真实发送")
    parser.add_argument("--host", action="store_true", help="使用宿主 AI 已写回的语义和评论 JSON，不调用外部模型 API")
    parser.add_argument("--semantic-file", default="data/host_semantic.local.json", help="宿主 AI 语义输出")
    parser.add_argument("--content-file", default="data/host_comments.local.json", help="宿主 AI 评论输出")
    parser.add_argument("--full-auto", action="store_true", help="调用已启用的全自动发送，仍需本机配置和额度")
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=600, help="每个子步骤超时秒数")
    args = parser.parse_args()
    if args.limit <= 0 or args.timeout <= 0:
        parser.error("--limit 和 --timeout 必须是正整数")
    if args.sample and args.full_auto:
        parser.error("--sample 禁止与 --full-auto 同时使用")
    if args.sample and args.input:
        parser.error("--sample 与 --input 不能同时使用")
    if args.sample and args.host:
        parser.error("--sample 使用合成 fixture，不能与 --host 同时使用")
    if args.host and not args.input:
        parser.error("--host 需要 --input；请先采集，再对同一输入完成 host_bridge 两阶段交接")
    return execute(args)


if __name__ == "__main__":
    raise SystemExit(main())
