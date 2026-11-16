"""重启 DeepWorks 引擎，并自动验证「网页内对话 → lifeos agent → MCP → SQLite」链路。

用法：
    python scripts/restart_engine.py            # 立即重启并验证
    python scripts/restart_engine.py --delay 20 # 20 秒后重启（用于不打断当前对话）

结果同时打印并写入 .deepworks/tmp/post-restart.log。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / ".deepworks" / "tmp" / "post-restart.log"
WS_ID = os.environ.get("LIFEOS_WORKSPACE_ID", "ws_dd8c6914e705")
APP = "http://127.0.0.1:8848"


def log(message: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {message}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def server_api(path: str, method: str = "GET", payload=None, timeout: float = 25):
    base = os.environ.get("DEEPWORKS_SERVER_URL", "http://127.0.0.1:51872").rstrip("/")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        base + path, data=body, method=method,
        headers={"Authorization": "Bearer " + os.environ.get("DEEPWORKS_SERVER_TOKEN", ""),
                 "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8")
        return json.loads(raw) if raw.strip() else {}


def workspace() -> dict:
    data = server_api("/workspaces")
    items = data if isinstance(data, list) else data.get("workspaces", [])
    for item in items:
        if item.get("id") == WS_ID:
            return item
    raise RuntimeError(f"workspace {WS_ID} not found")


def opencode_get(path: str, timeout: float = 10):
    info = workspace()
    oc = info.get("opencode") or {}
    base = oc.get("baseUrl") or info.get("baseUrl")
    pair = f"{oc.get('username', '')}:{oc.get('password', '')}".encode()
    url = f"{base}{path}{'&' if '?' in path else '?'}directory={urllib.parse.quote(info['path'])}"
    request = urllib.request.Request(
        url, headers={"Authorization": "Basic " + base64.b64encode(pair).decode()})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8")
        return json.loads(raw) if raw.strip() else {}


def app_post(path: str, payload: dict, timeout: float = 120) -> dict:
    request = urllib.request.Request(
        APP + path, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def wait_agent(limit: float = 180) -> tuple[bool, float]:
    started = time.time()
    while time.time() - started < limit:
        time.sleep(2)
        try:
            agents = opencode_get("/agent")
            names = {a.get("name") for a in agents if isinstance(a, dict)}
            if "lifeos" in names:
                return True, time.time() - started
        except Exception:  # noqa: BLE001 - 重启期间连接会抖动
            continue
    return False, time.time() - started


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--delay", type=float, default=0)
    args = parser.parse_args()
    if args.delay:
        log(f"{args.delay:.0f} 秒后重启引擎…")
        time.sleep(args.delay)

    old = ""
    try:
        old = (workspace().get("opencode") or {}).get("baseUrl", "")
    except Exception as exc:  # noqa: BLE001
        log(f"读取 workspace 失败：{exc}")

    log(f"请求重启引擎（原 engine {old}）；若引擎正忙会自动等待重试")
    started = time.time()
    reloaded = False
    while time.time() - started < 360:
        try:
            server_api(f"/workspace/{WS_ID}/engine/reload", "POST", {})
            reloaded = True
            break
        except urllib.error.HTTPError as exc:  # noqa: PERF203
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            if exc.code == 409:
                log(f"引擎忙（{detail}），10 秒后重试")
                time.sleep(10)
                continue
            log(f"FAIL reload：HTTP {exc.code} {detail}")
            return 1
        except Exception as exc:  # noqa: BLE001
            log(f"reload 异常：{exc}，10 秒后重试")
            time.sleep(10)
    if not reloaded:
        log("FAIL 等待 6 分钟仍无法重启（引擎一直忙）")
        return 1
    log(f"reload 已受理（等待 {time.time() - started:.0f}s）")

    ok, elapsed = wait_agent()
    if not ok:
        log(f"FAIL 等待 {elapsed:.0f}s 后仍未加载 lifeos agent")
        return 1
    log(f"PASS lifeos agent 已加载（等待 {elapsed:.0f}s）")

    try:
        log("opencode /mcp = " + json.dumps(opencode_get("/mcp"), ensure_ascii=False)[:300])
    except Exception as exc:  # noqa: BLE001
        log(f"读取 /mcp 失败：{exc}")

    time.sleep(22)  # 等 agent 可用性缓存过期

    checks = [
        ("查询", "我现在有几个目标？分别叫什么？"),
        ("写入", "明天下午三点提醒我提交周报"),
    ]
    for label, text in checks:
        started = time.time()
        try:
            result = app_post("/api/chat", {"text": text})
        except Exception as exc:  # noqa: BLE001
            log(f"FAIL {label}：请求异常 {exc}")
            continue
        used = time.time() - started
        engine = result.get("engine")
        tools = [t.get("tool") for t in result.get("tools") or []]
        log(f"{'PASS' if engine == 'main-agent' else 'FAIL'} {label}：engine={engine} "
            f"{used:.1f}s tools={tools}")
        log("  reply: " + (result.get("reply") or "").replace("\n", " ")[:300])

    try:
        ctx = json.loads(urllib.request.urlopen(APP + "/api/context", timeout=15).read().decode())
        log("今日安排：" + str(len((ctx.get("tasks") or []))))
    except Exception as exc:  # noqa: BLE001
        log(f"读取 context 失败：{exc}")

    log("完成。网页刷新后即可继续对话。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
