"""MCP 冒烟测试：启动子进程，走完整 initialize → tools/list → tools/call 流程。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="lifeos_smoke_"))


def send(proc, payload):
    proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
    proc.stdin.flush()


def recv(proc):
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("no response")
    return json.loads(line.decode("utf-8"))


def main() -> int:
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
               LIFEOS_DATA_DIR=str(TMP), LIFEOS_DB_PATH=str(TMP / "smoke.db"))
    proc = subprocess.Popen(
        [sys.executable, "-m", "lifeos.mcp_server"], cwd=str(ROOT),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    try:
        send(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "smoke", "version": "0"}}})
        init = recv(proc)
        send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = recv(proc)
        print("initialize:", init.get("result", {}).get("serverInfo"))
        names = [t["name"] for t in tools["result"]["tools"]]
        print("tools:", len(names))
        print(", ".join(names))
        send(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "lifeos_context_retrieve", "arguments": {}}})
        ctx = recv(proc)
        print("context isError:", ctx["result"]["isError"])
        send(proc, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "lifeos_task_create",
                               "arguments": {"title": "MCP 冒烟任务", "scheduled_date": "2026-11-06",
                                             "duration_min": 15}}})
        created = recv(proc)
        print("task_create isError:", created["result"]["isError"])
        print(created["result"]["content"][0]["text"][:300])
        return 0
    finally:
        proc.kill()
        err = proc.stderr.read().decode("utf-8", errors="replace")
        if err.strip():
            print("--- stderr ---")
            print(err[:2000])


if __name__ == "__main__":
    raise SystemExit(main())
