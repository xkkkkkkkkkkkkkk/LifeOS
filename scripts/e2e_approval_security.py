"""任务 03：用户审批权限保护 E2E。

运行：python scripts/e2e_approval_security.py
使用独立临时数据目录和 8856 端口，不触碰真实 data/lifeos.db。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN_DIR = ROOT / ".deepworks" / "tmp" / f"task03-e2e-{os.getpid()}"
PORT = 8856
BASE = f"http://127.0.0.1:{PORT}"
SECRET = "task03-e2e-secret"

sys.path.insert(0, str(ROOT))
RUN_DIR.mkdir(parents=True, exist_ok=True)
os.environ["LIFEOS_DATA_DIR"] = str(RUN_DIR)
os.environ["LIFEOS_DB_PATH"] = str(RUN_DIR / "lifeos.db")
os.environ["LIFEOS_APPROVAL_SECRET"] = SECRET
os.environ["PYTHONIOENCODING"] = "utf-8"

from lifeos import mcp_server  # noqa: E402
from lifeos import services as svc  # noqa: E402
from lifeos.db import init_db  # noqa: E402

import requests  # noqa: E402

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
    msg = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    out = mcp_server.handle_message(msg)
    if "error" in out:
        return out
    return (out.get("result") or {}).get("structuredContent") or {}


def new_proposal(title: str) -> str:
    payload = mcp_call("lifeos_goal_create", {
        "title": title,
        "description": "任务 03 审批安全 E2E，可安全删除",
        "days": 2,
        "duration_min": 5,
        "start_time": "20:00",
        "with_plan": True,
        "raw_text": f"建立测试目标：{title}",
    })
    proposal_id = payload.get("proposal_id")
    if not proposal_id:
        raise RuntimeError(f"创建测试提案失败：{payload}")
    return proposal_id


def wait_health(timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{BASE}/api/health", timeout=1):
                return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("测试服务器未启动")


def browser_headers(csrf: str | None = None) -> dict:
    headers = {
        "Origin": BASE,
        "Referer": f"{BASE}/",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
    }
    if csrf:
        headers["X-LifeOS-CSRF"] = csrf
    return headers


def main() -> int:
    init_db()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "lifeos.api:app", "--host", "127.0.0.1",
         "--port", str(PORT), "--log-level", "warning"],
        cwd=str(ROOT), env=os.environ.copy(),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        wait_health()
        session = requests.Session()
        r = session.get(f"{BASE}/api/approval/session", headers=browser_headers(), timeout=10)
        check("用户浏览器可获得审批会话", r.status_code == 200 and bool(r.json().get("csrf")),
              f"status={r.status_code}")
        csrf = r.json().get("csrf", "")

        # 1. Agent 创建测试提案
        pending_id = new_proposal("审批安全 E2E 待批准")
        row = svc.proposal_get(pending_id) or {}
        check("1. Agent 创建测试提案", row.get("status") == "pending", pending_id)

        # 2. Agent 审批工具已移除
        tools = mcp_server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in tools["result"]["tools"]]
        init = mcp_server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {}})
        instructions = init["result"]["instructions"]
        call = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "lifeos_proposal_approve", "arguments": {"proposal_id": pending_id}},
        })
        check("2. MCP 不再暴露审批工具",
              "lifeos_proposal_approve" not in names and "lifeos_proposal_reject" not in names
              and "lifeos_proposal_approve" not in instructions
              and call.get("error", {}).get("code") == -32602
              and (svc.proposal_get(pending_id) or {}).get("status") == "pending",
              f"tools={len(names)}")

        # 3. 用户批准
        r = session.post(f"{BASE}/api/proposals/{pending_id}/approve",
                         json={"confirm": True, "intent": "approve"},
                         headers=browser_headers(csrf), timeout=20)
        check("3. 用户批准", r.status_code == 200 and (svc.proposal_get(pending_id) or {}).get("status") == "applied",
              f"status={r.status_code} body={r.text[:160]}")

        # 4. 用户拒绝
        reject_id = new_proposal("审批安全 E2E 待拒绝")
        r = session.post(f"{BASE}/api/proposals/{reject_id}/reject",
                         json={"confirm": True, "intent": "reject", "reason_code": "user_declined"},
                         headers=browser_headers(csrf), timeout=20)
        check("4. 用户拒绝", r.status_code == 200 and (svc.proposal_get(reject_id) or {}).get("status") == "rejected",
              f"status={r.status_code}")

        # 5. 重复拒绝（以及重复批准）被拒绝
        r2 = session.post(f"{BASE}/api/proposals/{reject_id}/reject",
                          json={"confirm": True, "intent": "reject"},
                          headers=browser_headers(csrf), timeout=20)
        r3 = session.post(f"{BASE}/api/proposals/{pending_id}/approve",
                          json={"confirm": True, "intent": "approve"},
                          headers=browser_headers(csrf), timeout=20)
        check("5. 重复审批被拒绝",
              r2.status_code == 400 and r3.status_code == 400
              and (svc.proposal_get(reject_id) or {}).get("status") == "rejected"
              and (svc.proposal_get(pending_id) or {}).get("status") == "applied",
              f"reject={r2.status_code} approve={r3.status_code}")

        # 6. HTTP 绕过
        bypass_id = new_proposal("审批安全 E2E 待绕过")
        naked = requests.post(f"{BASE}/api/proposals/{bypass_id}/approve",
                              json={"confirm": True, "intent": "approve"}, timeout=10)
        no_origin = session.post(f"{BASE}/api/proposals/{bypass_id}/approve",
                                 json={"confirm": True, "intent": "approve"},
                                 headers={"X-LifeOS-CSRF": csrf, "Sec-Fetch-Site": "same-origin",
                                          "Sec-Fetch-Mode": "cors"}, timeout=10)
        no_confirm = session.post(f"{BASE}/api/proposals/{bypass_id}/approve",
                                  json={"intent": "approve"},
                                  headers=browser_headers(csrf), timeout=10)
        check("6. HTTP 绕过审批被拒绝",
              naked.status_code == 403 and no_origin.status_code == 403
              and no_confirm.status_code == 403
              and (svc.proposal_get(bypass_id) or {}).get("status") == "pending",
              f"naked={naked.status_code} origin={no_origin.status_code} confirm={no_confirm.status_code}")

        # 7. 过期提案
        expired_id = new_proposal("审批安全 E2E 已过期")
        with svc.tx() as conn:
            conn.execute("UPDATE proposals SET expires_at='2000-01-01T00:00:00' WHERE id=?",
                         (expired_id,))
        r = session.post(f"{BASE}/api/proposals/{expired_id}/approve",
                         json={"confirm": True, "intent": "approve"},
                         headers=browser_headers(csrf), timeout=20)
        r2 = session.post(f"{BASE}/api/proposals/{expired_id}/approve",
                          json={"confirm": True, "intent": "approve"},
                          headers=browser_headers(csrf), timeout=20)
        check("7. 过期提案不能执行",
              r.status_code == 400 and r2.status_code == 400
              and (svc.proposal_get(expired_id) or {}).get("status") == "expired",
              f"first={r.status_code} second={r2.status_code}")

        # 8. 前端审批请求契约（页面脚本确实带 CSRF 和 confirm）
        js = session.get(f"{BASE}/static/app.js?v=20261123a", timeout=10).text
        check("8. 前端审批交互已接入授权",
              "X-LifeOS-CSRF" in js and "/api/approval/session" in js
              and 'intent: "approve"' in js and 'intent: "reject"' in js,
              f"js={len(js)} bytes")

        # 审计
        logs = svc.audit_recent(40)
        tool_names = {log["tool_name"] for log in logs}
        statuses = {log["status"] for log in logs}
        denied = [log for log in logs if "审批请求被拒绝" in (log.get("summary") or "")]
        check("审计记录覆盖成功与拒绝",
              "lifeos_proposal_apply" in tool_names and "lifeos_proposal_reject" in tool_names
              and "failed" in statuses and bool(denied),
              f"tools={sorted(tool_names)} statuses={sorted(statuses)} denied={len(denied)}")

        print(f"\n{PASS} passed, {FAIL} failed")
        return 0 if FAIL == 0 else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
