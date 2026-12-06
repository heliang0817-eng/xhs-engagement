import argparse
import json
import os
import plistlib
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LABEL = "com.tappreading.xhs.daily"


def config_run_time():
    """默认运转时间取自动化配置，未配置时回退 09:00。"""
    for name in ("automation.local.json", "automation.example.json"):
        path = ROOT / "config" / name
        if not path.exists():
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8")).get("daily_run_time")
        except (OSError, json.JSONDecodeError):
            value = None
        if value:
            return str(value)
    return "09:00"


def parse_time(value):
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except ValueError as exc:
        raise argparse.ArgumentTypeError("时间必须是 HH:MM，例如 09:30") from exc
    return parsed.hour, parsed.minute


def job_arguments(args):
    command = [
        sys.executable, str(ROOT / "scripts/daily_job.py"),
        "--collect-account", args.collect_account,
        "--limit", str(args.limit), "--timeout", str(args.timeout),
    ]
    if args.full_auto:
        command.append("--full-auto")
    if args.sample:
        command.append("--sample")
    if args.input:
        command += ["--input", args.input]
    return command


def build_launchd_plist(args):
    hour, minute = parse_time(args.time)
    return {
        "Label": LABEL,
        "ProgramArguments": job_arguments(args),
        "WorkingDirectory": str(ROOT),
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "RunAtLoad": False,
        "KeepAlive": False,
        "ProcessType": "Background",
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        "StandardOutPath": str(ROOT / "state/launchd.out.log"),
        "StandardErrorPath": str(ROOT / "state/launchd.err.log"),
    }


def render_cron(args):
    hour, minute = parse_time(args.time)
    command = " ".join(shlex.quote(part) for part in job_arguments(args))
    return f"{minute} {hour} * * * cd {shlex.quote(str(ROOT))} && {command}"


def plist_path():
    return Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def main():
    parser = argparse.ArgumentParser(description="预览或管理本机每日任务；默认只预览，不安装")
    parser.add_argument("action", nargs="?", default="preview", choices=["preview", "install", "uninstall", "status"])
    parser.add_argument("--time", default=None, help="本机时间 HH:MM；省略时使用自动化配置的 daily_run_time")
    parser.add_argument("--collect-account", default="main")
    parser.add_argument("--input", help="可选人工导出 JSON；省略则采集")
    parser.add_argument("--sample", action="store_true", help="只调度合成 dry-run 演示")
    parser.add_argument("--full-auto", action="store_true", help="调度全自动发送，需先完成本机启用与实测")
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--yes", action="store_true", help="安装或卸载系统任务的显式确认")
    args = parser.parse_args()
    if args.limit <= 0 or args.timeout <= 0:
        parser.error("--limit 和 --timeout 必须是正整数")
    if args.sample and args.full_auto:
        parser.error("--sample 禁止与 --full-auto 同时使用")
    args.time = args.time or config_run_time()
    parse_time(args.time)
    path = plist_path()

    if args.action == "preview":
        if sys.platform == "darwin":
            print(plistlib.dumps(build_launchd_plist(args), sort_keys=False).decode())
            print("# 确认预览后，使用相同参数并追加 install --yes 安装；不会立即运行。")
        else:
            print(render_cron(args))
            print("# 将以上命令加入 crontab；凭据放项目 .env，不写入调度命令。")
        return
    if sys.platform != "darwin":
        raise SystemExit("自动安装目前仅支持 macOS launchd；其他系统请使用 preview 生成 cron。")
    if args.action == "status":
        if not path.exists():
            print({"installed": False, "path": str(path)})
            return
        result = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"],
            capture_output=True, text=True, check=False,
        )
        print({"installed": True, "path": str(path), "launchd_loaded": result.returncode == 0})
        if result.returncode:
            print(result.stderr.strip())
        return
    if not args.yes:
        raise SystemExit("安装或卸载必须显式加 --yes；请先使用 preview 检查内容")
    if args.action == "install":
        path.parent.mkdir(parents=True, exist_ok=True)
        (ROOT / "state").mkdir(parents=True, exist_ok=True)
        path.write_bytes(plistlib.dumps(build_launchd_plist(args), sort_keys=False))
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(path)], check=False, capture_output=True)
        subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)], check=True)
        print({"installed": True, "path": str(path), "run_at_load": False, "next_run": args.time})
        return
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(path)], check=False, capture_output=True)
    path.unlink(missing_ok=True)
    print({"installed": False, "path": str(path)})


if __name__ == "__main__":
    main()
