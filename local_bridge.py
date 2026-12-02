#!/usr/bin/env python3
"""
AntigravityWeb 本地电脑桥接器 & 桌面会话同步工具 (反重力版 CMCP)

功能：
1. 建立本地电脑 -> 云端 AntigravityWeb 的加密反向 WebSocket 隧道，让云端 Agent 无需上传即可直接受控读写本机授权目录文件。
2. 自动增量扫描本机 Antigravity 桌面客户端 (~/.gemini/antigravity/brain) 的历史对话并同步至云端网页列表。
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import platform
import re
import socket
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import httpx
import websockets

CONFIG_FILE = Path(__file__).resolve().parent / ".local_bridge.json"
USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>")


def _is_within_allowed(target: Path, allowed_roots: List[Path]) -> bool:
    resolved = target.resolve()
    for root in allowed_roots:
        try:
            resolved.relative_to(root.resolve())
            return True
        except ValueError:
            continue
    return False


def _scan_local_desktop_conversations(max_convs: int = 30) -> List[Dict[str, Any]]:
    """Read local Antigravity 2.0 desktop transcripts from ~/.gemini/antigravity/brain."""
    brain_dir = Path.home() / ".gemini" / "antigravity" / "brain"
    if not brain_dir.is_dir():
        return []

    candidates: List[tuple[float, Path]] = []
    for child in brain_dir.iterdir():
        if not child.is_dir():
            continue
        t_file = child / ".system_generated" / "logs" / "transcript_full.jsonl"
        if not t_file.is_file():
            t_file = child / ".system_generated" / "logs" / "transcript.jsonl"
        if t_file.is_file():
            try:
                candidates.append((t_file.stat().st_mtime, t_file))
            except OSError:
                continue

    candidates.sort(key=lambda x: -x[0])
    results: List[Dict[str, Any]] = []

    for _, t_path in candidates[:max_convs]:
        conv_id = t_path.parent.parent.parent.name
        messages: List[Dict[str, Any]] = []
        first_user_title = ""
        created_at = ""
        updated_at = ""

        try:
            for raw_line in t_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not raw_line.strip():
                    continue
                try:
                    entry = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue

                etype = entry.get("type", "")
                ts = entry.get("created_at", "")
                if ts and not created_at:
                    created_at = ts
                if ts:
                    updated_at = ts

                if etype == "USER_INPUT":
                    raw_c = entry.get("content", "")
                    m = USER_REQ_RE.search(raw_c)
                    clean_c = m.group(1).strip() if m else raw_c.strip()
                    if not clean_c or clean_c.startswith("[Message] timestamp="):
                        continue
                    if not first_user_title:
                        first_user_title = clean_c.splitlines()[0][:42]
                    messages.append(
                        {
                            "step_index": entry.get("step_index", len(messages)),
                            "role": "user",
                            "content": clean_c[:8000],
                            "created_at": ts,
                        }
                    )
                elif etype == "PLANNER_RESPONSE" and entry.get("content"):
                    messages.append(
                        {
                            "step_index": entry.get("step_index", len(messages)),
                            "role": "assistant",
                            "content": str(entry.get("content", ""))[:12000],
                            "thinking": str(entry.get("thinking", ""))[:2000],
                            "created_at": ts,
                        }
                    )
        except OSError:
            continue

        if messages:
            results.append(
                {
                    "id": conv_id,
                    "title": first_user_title or f"桌面对话 {conv_id[:8]}",
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "messages": messages[-40:],
                }
            )

    return results


def _execute_local_rpc(
    method: str,
    params: Dict[str, Any],
    allowed_roots: List[Path],
    commands_enabled: bool,
) -> Any:
    if method == "pc_list_dir":
        raw_p = (params.get("path") or "").strip()
        if not raw_p:
            return {
                "current_path": "",
                "entries": [
                    {"name": str(r), "path": str(r), "type": "dir", "size": 0}
                    for r in allowed_roots
                ],
            }
        target = Path(raw_p).expanduser().resolve()
        if not _is_within_allowed(target, allowed_roots):
            raise PermissionError(f"路径不在本机授权目录范围内: {target}")
        if not target.is_dir():
            raise FileNotFoundError(f"目录不存在: {target}")
        entries = []
        for child in sorted(target.iterdir(), key=lambda p: (0 if p.is_dir() else 1, p.name.lower())):
            if child.name.startswith(".") and child.name not in (".env.example", ".gitignore"):
                continue
            try:
                st = child.stat()
                entries.append(
                    {
                        "name": child.name,
                        "path": str(child.resolve()),
                        "type": "dir" if child.is_dir() else "file",
                        "size": 0 if child.is_dir() else st.st_size,
                    }
                )
            except OSError:
                continue
        return {"current_path": str(target), "entries": entries[:300]}

    if method == "pc_read_file":
        raw_p = (params.get("path") or "").strip()
        if not raw_p:
            raise ValueError("缺少参数 path")
        target = Path(raw_p).expanduser().resolve()
        if not _is_within_allowed(target, allowed_roots):
            raise PermissionError(f"禁止读取未授权目录之外的文件: {target}")
        if not target.is_file():
            raise FileNotFoundError(f"文件不存在: {target}")
        size = target.stat().st_size
        if size > 2 * 1024 * 1024:
            raise ValueError("文件超过 2MB 文本读取上限")
        return {
            "path": str(target),
            "size": size,
            "content": target.read_text(encoding="utf-8", errors="replace"),
        }

    if method == "pc_write_file":
        raw_p = (params.get("path") or "").strip()
        content = params.get("content", "")
        if not raw_p:
            raise ValueError("缺少参数 path")
        target = Path(raw_p).expanduser().resolve()
        if not _is_within_allowed(target, allowed_roots):
            raise PermissionError(f"禁止写入未授权目录之外的路径: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"ok": True, "path": str(target), "bytes_written": len(content.encode("utf-8"))}

    if method == "pc_run_command":
        if not commands_enabled:
            raise PermissionError("本机连接器默认关闭了远程命令执行；如需开启请在启动时加上 --enable-commands")
        cmd = (params.get("command") or "").strip()
        cwd_raw = (params.get("cwd") or "").strip()
        cwd = Path(cwd_raw).resolve() if cwd_raw else allowed_roots[0]
        if not _is_within_allowed(cwd, allowed_roots):
            raise PermissionError(f"工作目录不在授权范围内: {cwd}")
        res = subprocess.run(
            cmd,
            cwd=str(cwd),
            shell=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        return {"returncode": res.returncode, "stdout": res.stdout[-8000:], "stderr": res.stderr[-4000:]}

    raise ValueError(f"未知的本机调用方法: {method}")


async def run_bridge(cfg: Dict[str, Any], sync_only: bool = False) -> None:
    server_url = cfg["server"].rstrip("/")
    password = cfg["password"]
    device_name = cfg.get("device_name") or socket.gethostname()
    allowed_roots = [Path(p).expanduser().resolve() for p in cfg["allow_dirs"]]
    commands_enabled = bool(cfg.get("enable_commands", False))
    sync_desktop = bool(cfg.get("sync_desktop", True))

    for r in allowed_roots:
        r.mkdir(parents=True, exist_ok=True)

    print("=" * 64)
    print(f"  💻 AntigravityWeb 本地电脑桥接器 ({device_name})")
    print("=" * 64)
    print(f"  云端地址 : {server_url}")
    print(f"  授权目录 : {', '.join(str(r) for r in allowed_roots)}")
    print(f"  命令执行 : {'已开启' if commands_enabled else '已禁用 (仅文件读写)'}")
    print(f"  会话同步 : {'已开启' if sync_desktop else '已关闭'}")
    print("=" * 64)

    while True:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                login_resp = await client.post(
                    f"{server_url}/api/auth/login",
                    json={"password": password},
                )
                if login_resp.status_code != 200:
                    print(f"❌ 登录云端失败 (HTTP {login_resp.status_code}): 请检查网址与网页密码是否正确。")
                    await asyncio.sleep(10)
                    continue
                token = login_resp.json()["token"]

                if sync_desktop:
                    convs = _scan_local_desktop_conversations()
                    if convs:
                        s_resp = await client.post(
                            f"{server_url}/api/sync/desktop-conversations",
                            headers={"Authorization": f"Bearer {token}"},
                            json={"device_name": device_name, "conversations": convs},
                        )
                        if s_resp.status_code == 200:
                            st = s_resp.json()
                            print(f"🔄 桌面端对话同步完成：扫描 {len(convs)} 个会话 (新增会话 {st.get('conversations_added', 0)}，新增消息 {st.get('messages_added', 0)})")

                if sync_only:
                    return

            ws_scheme = "wss://" if server_url.startswith("https://") else "ws://"
            host_part = re.sub(r"^https?://", "", server_url)
            ws_uri = f"{ws_scheme}{host_part}/ws/local-bridge?token={token}"

            async with websockets.connect(ws_uri, ping_interval=25, ping_timeout=20, max_size=8 * 1024 * 1024) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "type": "hello",
                            "device_name": device_name,
                            "os_info": f"{platform.system()} {platform.release()}",
                            "allowed_dirs": [str(r) for r in allowed_roots],
                            "commands_enabled": commands_enabled,
                        }
                    )
                )
                ack = json.loads(await ws.recv())
                print(f"✅ 已连接至云端工作台 (通道 ID: {ack.get('client_id')})！现在可在网页直接发指令读写本机文件。")

                last_sync = asyncio.get_running_loop().time()
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=60.0)
                    except asyncio.TimeoutError:
                        # Periodic incremental desktop conversation sync every 3 minutes
                        now_t = asyncio.get_running_loop().time()
                        if sync_desktop and (now_t - last_sync > 180):
                            last_sync = now_t
                            try:
                                convs = _scan_local_desktop_conversations()
                                if convs:
                                    async with httpx.AsyncClient(timeout=15.0) as c2:
                                        await c2.post(
                                            f"{server_url}/api/sync/desktop-conversations",
                                            headers={"Authorization": f"Bearer {token}"},
                                            json={"device_name": device_name, "conversations": convs},
                                        )
                            except Exception:
                                pass
                        continue

                    msg = json.loads(raw)
                    if msg.get("type") == "rpc_request":
                        req_id = msg["id"]
                        method = msg.get("method", "")
                        params = msg.get("params") or {}
                        print(f"📥 收到云端操作请求: {method} {params.get('path') or params.get('command') or ''}")
                        try:
                            result = _execute_local_rpc(method, params, allowed_roots, commands_enabled)
                            await ws.send(json.dumps({"type": "rpc_response", "id": req_id, "ok": True, "result": result}))
                        except Exception as exc:
                            await ws.send(json.dumps({"type": "rpc_response", "id": req_id, "ok": False, "error": str(exc)}))

        except KeyboardInterrupt:
            print("\n👋 已手动停止本地桥接器。")
            break
        except Exception as exc:
            print(f"⚠️ 连接断开 ({exc})，5 秒后自动重连...")
            if sync_only:
                break
            await asyncio.sleep(5)


def load_or_prompt_config(args: argparse.Namespace) -> Dict[str, Any]:
    saved: Dict[str, Any] = {}
    if CONFIG_FILE.is_file() and not args.reconfigure:
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass

    server = args.server or saved.get("server") or ""
    password = args.password or saved.get("password") or ""
    allow_dirs = args.allow_dir or saved.get("allow_dirs") or []

    if not server:
        server = input("1. 请输入你的 AntigravityWeb 网址 (例如 https://agy.blanky.win): ").strip()
    if not password:
        password = getpass.getpass("2. 请输入网页登录密码: ").strip()
    if not allow_dirs:
        default_dir = str(Path.home() / "Desktop")
        raw_dirs = input(f"3. 请输入允许网页直接读写的本地目录 (多个用英文逗号分隔，直接回车默认 {default_dir}): ").strip()
        allow_dirs = [d.strip() for d in raw_dirs.split(",") if d.strip()] if raw_dirs else [default_dir]

    cfg = {
        "server": server,
        "password": password,
        "device_name": args.name or saved.get("device_name") or socket.gethostname(),
        "allow_dirs": allow_dirs,
        "enable_commands": bool(args.enable_commands or saved.get("enable_commands", False)),
        "sync_desktop": not args.no_sync,
    }

    try:
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return cfg


def main() -> None:
    parser = argparse.ArgumentParser(description="AntigravityWeb Local PC Bridge & Desktop Conversation Sync")
    parser.add_argument("--server", help="AntigravityWeb URL, e.g. https://agy.blanky.win")
    parser.add_argument("--password", help="Web login password")
    parser.add_argument("--allow-dir", action="append", help="Authorized local folder path (repeatable)")
    parser.add_argument("--name", help="Display name for this computer")
    parser.add_argument("--enable-commands", action="store_true", help="Also allow Agent to run shell commands on this PC")
    parser.add_argument("--no-sync", action="store_true", help="Disable automatic desktop conversation sync")
    parser.add_argument("--sync-only", action="store_true", help="Sync desktop conversations once and exit")
    parser.add_argument("--reconfigure", action="store_true", help="Re-enter server URL, password, and allowed folders")
    args = parser.parse_args()

    cfg = load_or_prompt_config(args)
    try:
        asyncio.run(run_bridge(cfg, sync_only=args.sync_only))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
