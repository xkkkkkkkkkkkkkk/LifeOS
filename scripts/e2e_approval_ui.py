"""任务 03：前端审批交互 E2E（真实浏览器点击 + 截图）。

运行：python scripts/e2e_approval_ui.py
使用独立临时数据目录和 8857 端口，不触碰真实 data/lifeos.db。
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN_DIR = ROOT / ".deepworks" / "tmp" / f"task03-ui-{os.getpid()}"
OUT_DIR = ROOT / "outputs" / "lifeos-approval-security"
PORT = 8857
BASE = f"http://127.0.0.1:{PORT}"
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
CHROME_PORT = 9341

sys.path.insert(0, str(ROOT))
RUN_DIR.mkdir(parents=True, exist_ok=True)
OUT_DIR.mkdir(parents=True, exist_ok=True)
os.environ["LIFEOS_DATA_DIR"] = str(RUN_DIR)
os.environ["LIFEOS_DB_PATH"] = str(RUN_DIR / "lifeos.db")
os.environ["LIFEOS_APPROVAL_SECRET"] = "task03-ui-secret"
os.environ["PYTHONIOENCODING"] = "utf-8"

from lifeos import mcp_server  # noqa: E402
from lifeos import services as svc  # noqa: E402
from lifeos.db import init_db  # noqa: E402

import websocket  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS {name}" + (f" | {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"FAIL {name}" + (f" | {detail}" if detail else ""))


def mcp_call(name: str, arguments: dict) -> dict:
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": name, "arguments": arguments}}
    out = mcp_server.handle_message(msg)
    return (out.get("result") or {}).get("structuredContent") or {}


def new_proposal(title: str) -> str:
    payload = mcp_call("lifeos_goal_create", {
        "title": title, "days": 2, "duration_min": 5, "start_time": "20:00",
        "with_plan": True, "raw_text": f"建立测试目标：{title}",
    })
    proposal_id = payload.get("proposal_id")
    if not proposal_id:
        raise RuntimeError(f"创建测试提案失败：{payload}")
    return proposal_id


def wait_http(url: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1):
                return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError(f"等待超时：{url}")


class CDP:
    def __init__(self) -> None:
        self.seq = 0
        self.events: list[dict] = []
        self.ws = None

    def send(self, method: str, params: dict | None = None) -> dict:
        self.seq += 1
        self.ws.send(json.dumps({"id": self.seq, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.seq:
                return msg.get("result") or {}
            if msg.get("method"):
                self.events.append(msg)

    def eval(self, expression: str):
        result = self.send("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": True,
        })
        return (result.get("result") or {}).get("value")


def main() -> int:
    init_db()
    approve_id = new_proposal("审批安全 UI 待批准")
    reject_id = new_proposal("审批安全 UI 待拒绝")

    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "lifeos.api:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=str(ROOT), env=os.environ.copy(),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    chrome = None
    cdp = CDP()
    try:
        wait_http(f"{BASE}/api/health")
        profile = RUN_DIR / "chrome-profile"
        profile.mkdir(exist_ok=True)
        chrome = subprocess.Popen([
            str(CHROME), "--headless=new", f"--remote-debugging-port={CHROME_PORT}",
            f"--user-data-dir={profile}", "--window-size=1440,1000", "--hide-scrollbars",
            "--no-first-run", "--no-default-browser-check", "--disable-gpu", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_http(f"http://127.0.0.1:{CHROME_PORT}/json/version")
        target = json.load(urllib.request.urlopen(
            urllib.request.Request(
                f"http://127.0.0.1:{CHROME_PORT}/json/new?{urllib.parse.quote(BASE + '/')}",
                method="PUT"), timeout=10))
        cdp.ws = websocket.create_connection(target["webSocketDebuggerUrl"], timeout=60)
        cdp.send("Runtime.enable")
        cdp.send("Log.enable")
        cdp.send("Page.enable")
        cdp.send("Network.enable")
        cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
        cdp.send("Page.navigate", {"url": BASE + "/"})
        time.sleep(6)

        errors = []
        for event in cdp.events:
            if event.get("method") == "Runtime.exceptionThrown":
                details = event["params"]["exceptionDetails"]
                errors.append(details.get("text") or (details.get("exception") or {}).get("description"))
            if event.get("method") == "Log.entryAdded":
                entry = event["params"]["entry"]
                if entry.get("level") == "error":
                    errors.append(entry.get("text"))
        check("前端页面无 JS 异常", not errors, str(errors[:2]))

        count = cdp.eval("document.querySelectorAll('[data-action=\\\"approve-proposal\\\"]').length")
        check("待审批提案已渲染", bool(count), f"buttons={count}")

        cdp.eval(
            "document.querySelector('[data-proposal=\\\"" + approve_id
            + "\\\"]').scrollIntoView({block: 'center'})"
        )
        time.sleep(0.8)
        data = cdp.send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})["data"]
        before = OUT_DIR / "ui-pending-proposal.png"
        before.write_bytes(base64.b64decode(data))

        # 真实点击：确认框由测试自动接受，其余走前端原有 approve 流程。
        cdp.eval("window.confirm = () => true")
        clicked = cdp.eval(
            "(() => { const b = document.querySelector('[data-action=\\\"approve-proposal\\\"][data-id=\\\""
            + approve_id + "\\\"]'); if (!b) return false; b.click(); return true; })()"
        )
        check("点击批准按钮", clicked is True)
        time.sleep(1.5)
        row = svc.proposal_get(approve_id) or {}
        check("UI 批准后提案已执行", row.get("status") == "applied", str(row.get("status")))

        data = cdp.send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})["data"]
        after = OUT_DIR / "ui-approval-success.png"
        after.write_bytes(base64.b64decode(data))

        # 拒绝也走同一套授权头，确认前端两个入口都正常。
        cdp.eval("window.confirm = () => true")
        rejected = cdp.eval(
            "(() => { const b = document.querySelector('[data-action=\\\"reject-proposal\\\"][data-id=\\\""
            + reject_id + "\\\"]'); if (!b) return false; b.click(); return true; })()"
        )
        check("点击拒绝按钮", rejected is True)
        time.sleep(1.5)
        check("UI 拒绝后提案状态正确", (svc.proposal_get(reject_id) or {}).get("status") == "rejected")

        print(f"\n{PASS} passed, {FAIL} failed")
        print(f"截图：{before}")
        print(f"截图：{after}")
        return 0 if FAIL == 0 else 1
    finally:
        if cdp.ws:
            cdp.ws.close()
        if chrome:
            chrome.terminate()
        server.terminate()
        for p in (chrome, server):
            if not p:
                continue
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    raise SystemExit(main())
