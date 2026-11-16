"""可复现地重启 LifeOS Web 服务（Windows / macOS / Linux 通用）。

    python scripts/restart_web.py            # 默认 8848
    python scripts/restart_web.py --port 9000

行为：
1. 找到监听目标端口的进程并结束它（只结束 python 进程，避免误杀）；
2. 等待端口释放；
3. 以脱离当前终端的方式启动 launch.py，日志写到 .deepworks/tmp/；
4. 轮询 /api/health，失败时把日志尾部打出来，方便定位真正的启动错误。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / ".deepworks" / "tmp"
OUT_LOG = LOG_DIR / "lifeos-server.log"
ERR_LOG = LOG_DIR / "lifeos-server.err.log"


def _listeners(port: int) -> list[int]:
    """返回监听该端口的 PID（不依赖 psutil）。"""
    pids: list[int] = []
    if os.name == "nt":
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                                 text=True, errors="replace", timeout=15).stdout
        except (OSError, subprocess.SubprocessError):
            return pids
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
                if parts[1].rsplit(":", 1)[-1] == str(port):
                    try:
                        pids.append(int(parts[4]))
                    except ValueError:
                        continue
    else:
        try:
            out = subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
                                 capture_output=True, text=True, timeout=15).stdout
            pids = [int(x) for x in out.split() if x.strip().isdigit()]
        except (OSError, subprocess.SubprocessError):
            pass
    return sorted(set(pids))


def _is_python(pid: int) -> bool:
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, errors="replace", timeout=15).stdout
            return "python" in out.lower()
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        return "python" in Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").lower()
    except OSError:
        return True


def _kill(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=15)
    else:
        subprocess.run(["kill", "-TERM", str(pid)], capture_output=True, timeout=15)


def _health(port: int) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
            body = json.loads(response.read().decode("utf-8", errors="replace"))
        return True, f"db={body.get('db')} exists={body.get('db_exists')}"
    except (urllib.error.URLError, json.JSONDecodeError, OSError) as exc:
        return False, str(exc)


def _tail(path: Path, lines: int = 20) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])


def _start(port: int) -> subprocess.Popen:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    out = open(OUT_LOG, "ab")
    err = open(ERR_LOG, "ab")
    kwargs: dict = {
        "cwd": str(ROOT),
        "stdout": out,
        "stderr": err,
        "stdin": subprocess.DEVNULL,
        "env": {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen([sys.executable, "launch.py", "--port", str(port)], **kwargs)


def main() -> int:
    parser = argparse.ArgumentParser(description="重启 LifeOS Web 服务")
    parser.add_argument("--port", type=int, default=int(os.environ.get("LIFEOS_PORT", "8848")))
    parser.add_argument("--timeout", type=float, default=30)
    args = parser.parse_args()

    stale = [pid for pid in _listeners(args.port) if _is_python(pid)]
    for pid in stale:
        print(f"[restart] 结束占用 {args.port} 的进程 pid={pid}")
        _kill(pid)
    for _ in range(40):
        if not _listeners(args.port):
            break
        time.sleep(0.25)
    if _listeners(args.port):
        print(f"[restart] 端口 {args.port} 仍被占用：{_listeners(args.port)}")
        return 1

    print(f"[restart] 启动 python launch.py --port {args.port}")
    proc = _start(args.port)
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            print(f"[restart] 启动失败，进程已退出（code={proc.returncode}）")
            print(_tail(ERR_LOG) or _tail(OUT_LOG))
            return 1
        ok, detail = _health(args.port)
        if ok:
            print(f"[restart] 成功：http://127.0.0.1:{args.port}  pid={proc.pid}")
            print(f"[restart] health: {detail}")
            return 0
        time.sleep(1)
    print(f"[restart] 超时：{args.timeout:.0f}s 内没有响应 {args.port}")
    print(_tail(ERR_LOG) or _tail(OUT_LOG))
    return 1


if __name__ == "__main__":
    sys.exit(main())
