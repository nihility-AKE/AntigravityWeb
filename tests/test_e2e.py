from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

_TMP_DIR = tempfile.mkdtemp(prefix="agyweb_v2_test_")
os.environ["AGYWEB_DATA_DIR"] = str(Path(_TMP_DIR) / "data")
os.environ["AGYWEB_PROJECTS_ROOT"] = str(Path(_TMP_DIR) / "projects")
os.environ["AGYWEB_PASSWORD"] = "TestPass#2026"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app, bridge_mgr  # noqa: E402
from local_bridge import _execute_local_rpc  # noqa: E402
import threading  # noqa: E402


def run_all_tests() -> None:
    with TestClient(app) as client:
        # 1. Health & Auth guard
        r = client.get("/api/health")
        assert r.status_code == 200 and r.json()["status"] == "ok"
        assert client.get("/api/projects").status_code == 401

        # 2. Login
        assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
        r_login = client.post("/api/auth/login", json={"password": "TestPass#2026"})
        assert r_login.status_code == 200 and r_login.json()["ok"] is True

        # 3. Projects, Standalone Scratch & Project Settings Override
        proj_data = client.get("/api/projects").json()
        projs = proj_data["projects"]
        assert len(projs) >= 1 and proj_data["standalone"]["is_standalone"] == 1
        proj_id = projs[0]["id"]

        patch_proj = client.patch(
            f"/api/projects/{proj_id}",
            json={"permission_mode": "turbo", "sandbox_mode": "on"},
        )
        assert patch_proj.status_code == 200 and patch_proj.json()["project"]["permission_mode"] == "turbo"

        standalone_conv = client.post(
            "/api/conversations",
            json={"standalone": True, "title": "Scratch Idea"},
        )
        assert standalone_conv.status_code == 200
        assert standalone_conv.json()["conversation"]["is_standalone"] == 1

        # 4. Global Settings (Interface Layout + Permission Rules)
        s_resp = client.patch(
            "/api/settings",
            json={"interface_layout": "knowledge-work", "global_permission_preset": "auto"},
        )
        assert s_resp.status_code == 200 and s_resp.json()["settings"]["interface_layout"] == "knowledge-work"
        client.patch("/api/settings", json={"interface_layout": "software-engineering"})

        # 5. Antigravity 2.0 Streaming Showcase (/demo) with Context Chips, Subagent, Plan & Diff
        conv_id = client.post(
            "/api/conversations",
            json={"project_id": proj_id, "title": "New Conversation"},
        ).json()["conversation"]["id"]

        received_types = []
        created_artifacts = []
        with client.websocket_connect("/ws/chat") as ws:
            ws.send_json(
                {
                    "action": "send",
                    "conversation_id": conv_id,
                    "prompt": "/demo",
                    "chips": [{"kind": "quote", "label": "Sample Quote", "value": "Test quoted line"}],
                    "model": "",
                    "effort": "high",
                    "permission_mode": "inherit",
                }
            )
            while True:
                ev = ws.receive_json()
                received_types.append(ev["type"])
                if ev["type"] == "artifact_created":
                    created_artifacts.append(ev["artifact"])
                if ev["type"] == "turn_end":
                    assert ev["status"] == "done"
                    break

        assert {"turn_start", "thought", "step", "text_delta", "turn_end"}.issubset(set(received_types))
        kinds = {a["kind"] for a in created_artifacts}
        assert {"plan", "mermaid", "html"}.issubset(kinds), f"Expected plan/mermaid/html, got {kinds}"

        # 6. Artifact Review Comment & CSP Sandbox
        plan_art = next(a for a in created_artifacts if a["kind"] == "plan")
        c_art = client.post(
            f"/api/artifacts/{plan_art['id']}/comments",
            json={"quote": "Data Model", "comment": "Add created_at field"},
        )
        assert c_art.status_code == 200 and len(c_art.json()["artifact"]["comments"]) == 1

        html_art = next(a for a in created_artifacts if a["kind"] == "html")
        raw_resp = client.get(f"/api/artifacts/{html_art['id']}/raw")
        assert "sandbox allow-scripts" in raw_resp.headers.get("content-security-policy", "")

        # 7. Overview Review Stats (+14 -0 on bookmarks_api.py) & @ Mentions Fuzzy Search
        rev = client.get("/api/review", params={"project_id": proj_id}).json()
        assert rev["total_added"] >= 10 and any(f["rel_path"] == "bookmarks_api.py" for f in rev["files"]), rev

        mentions = client.get("/api/mentions/search", params={"q": "bkmk", "project_id": proj_id}).json()
        assert any("bookmarks_api.py" in it["label"] for it in mentions["items"]), mentions

        # 8. Customizations Discovery & Scheduled Tasks
        cust = client.get("/api/customizations", params={"project_id": proj_id})
        assert cust.status_code == 200 and "skills" in cust.json()

        sched = client.post(
            "/api/schedules",
            json={"project_id": proj_id, "name": "Nightly Check", "prompt": "/demo", "interval_minutes": 30},
        )
        assert sched.status_code == 200
        sched_id = sched.json()["schedule"]["id"]
        run_now = client.post(f"/api/schedules/{sched_id}/run")
        assert run_now.status_code == 200 and run_now.json()["ok"] is True

        # 9. OAuth Wizard Endpoints
        oa_st = client.get("/api/system/oauth/status")
        assert oa_st.status_code == 200 and "state" in oa_st.json()
        oa_start = client.post("/api/system/oauth/start")
        assert oa_start.status_code == 200 and oa_start.json()["state"] in ("cli_missing", "starting", "awaiting_code", "completed")
        oa_cancel = client.post("/api/system/oauth/cancel")
        assert oa_cancel.status_code == 200

        # 10. Path Traversal Guard & WebSocket Terminal
        assert client.get("/api/files/read", params={"project_id": proj_id, "rel_path": "../../etc/passwd"}).status_code == 403
        with client.websocket_connect(f"/ws/terminal?project_id={proj_id}") as term_ws:
            assert term_ws.receive_json()["type"] == "output"

        # 11. Quota Monitor & True 3-State Auth Status + Model List Parsing
        sys_st = client.get("/api/system/status").json()
        assert "quota" in sys_st and "bridge" in sys_st
        assert sys_st["models"] and sys_st["models"][0]["id"] == ""
        q_data = client.get("/api/system/quota", params={"refresh": "false"}).json()
        assert q_data["account_state"] in ("signed_in", "signed_out", "api_key", "cli_missing")
        assert isinstance(q_data["badge_text"], str) and len(q_data["badge_text"]) > 0

        # 12. Local PC Reverse WebSocket Bridge + Direct File Read/Write + Loopback MCP RPC
        pc_allowed = Path(_TMP_DIR) / "mock_local_pc"
        pc_allowed.mkdir(parents=True, exist_ok=True)
        (pc_allowed / "hello.txt").write_text("from-local-pc", encoding="utf-8")

        with client.websocket_connect("/ws/local-bridge") as b_ws:
            b_ws.send_json(
                {
                    "device_name": "Test-WinPC",
                    "os_info": "Windows 11",
                    "allowed_dirs": [str(pc_allowed)],
                    "commands_enabled": False,
                }
            )
            ack = b_ws.receive_json()
            assert ack["type"] == "hello_ack"

            br_st = client.get("/api/bridge/status").json()
            assert br_st["connected"] is True and br_st["active_device"]["device_name"] == "Test-WinPC"

            def _responder() -> None:
                for _ in range(4):
                    req = b_ws.receive_json()
                    if req.get("type") != "rpc_request":
                        continue
                    try:
                        res = _execute_local_rpc(req["method"], req["params"], [pc_allowed], False)
                        b_ws.send_json({"type": "rpc_response", "id": req["id"], "ok": True, "result": res})
                    except Exception as exc:
                        b_ws.send_json({"type": "rpc_response", "id": req["id"], "ok": False, "error": str(exc)})

            t = threading.Thread(target=_responder, daemon=True)
            t.start()

            r_list = client.post("/api/bridge/rpc", json={"method": "pc_list_dir", "params": {"path": str(pc_allowed)}})
            assert r_list.status_code == 200 and any(e["name"] == "hello.txt" for e in r_list.json()["result"]["entries"])

            r_read = client.post(
                "/api/bridge/rpc",
                json={"method": "pc_read_file", "params": {"path": str(pc_allowed / "hello.txt")}},
            )
            assert r_read.status_code == 200 and r_read.json()["result"]["content"] == "from-local-pc"

            r_write = client.post(
                "/api/internal/bridge-rpc",
                headers={"X-Bridge-Secret": bridge_mgr.internal_secret},
                json={
                    "method": "pc_write_file",
                    "params": {"path": str(pc_allowed / "written_by_cloud.py"), "content": "x = 42\n"},
                },
            )
            assert r_write.status_code == 200 and (pc_allowed / "written_by_cloud.py").read_text(encoding="utf-8") == "x = 42\n"

            # Verify sandbox blocks paths outside allowed_dirs
            r_deny = client.post(
                "/api/bridge/rpc",
                json={"method": "pc_read_file", "params": {"path": str(Path(_TMP_DIR) / "outside.txt")}},
            )
            assert r_deny.status_code == 400
            t.join(timeout=5.0)

        # 13. Incremental Desktop Conversation Sync
        sync_res = client.post(
            "/api/sync/desktop-conversations",
            json={
                "device_name": "Test-WinPC",
                "conversations": [
                    {
                        "id": "desk-conv-001",
                        "title": "本地桌面同步测试会话",
                        "messages": [
                            {"step_index": 1, "role": "user", "content": "帮我检查本地配置"},
                            {"step_index": 2, "role": "assistant", "content": "本地配置检查完毕！"},
                        ],
                    }
                ],
            },
        )
        assert sync_res.status_code == 200 and sync_res.json()["messages_added"] == 2
        synced_detail = client.get("/api/conversations/pcsync-desk-conv-001")
        assert synced_detail.status_code == 200 and len(synced_detail.json()["messages"]) == 2

        # 14. Verify stdio MCP server (local_pc_mcp.py) JSON-RPC 2.0 protocol
        import json as _json
        import subprocess as _sp
        mcp_in = "\n".join(
            [
                _json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                _json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            ]
        ) + "\n"
        mcp_proc = _sp.run(
            [sys.executable, str(ROOT_DIR / "app" / "local_pc_mcp.py")],
            input=mcp_in,
            text=True,
            capture_output=True,
            timeout=10,
        )
        assert mcp_proc.returncode == 0
        mcp_lines = [_json.loads(ln) for ln in mcp_proc.stdout.strip().splitlines() if ln.strip()]
        assert len(mcp_lines) == 2 and any(t["name"] == "pc_read_file" for t in mcp_lines[1]["result"]["tools"])

        # 15. Verify LF line endings on Linux scripts
        for script_rel in ("install.sh", "uninstall.sh", "scripts/agyweb", "scripts/agyweb.service"):
            assert b"\r\n" not in (ROOT_DIR / script_rel).read_bytes(), f"CRLF found in {script_rel}"

    print("✅ ALL 15 ANTIGRAVITY 2.0 E2E TEST SUITES PASSED!")


if __name__ == "__main__":
    run_all_tests()
