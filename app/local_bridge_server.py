from __future__ import annotations

import asyncio
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List

from fastapi import HTTPException, WebSocket, WebSocketDisconnect


@dataclass
class ConnectedPC:
    client_id: str
    websocket: WebSocket
    device_name: str
    os_info: str
    allowed_dirs: List[str]
    commands_enabled: bool
    connected_at: str
    pending: Dict[str, asyncio.Future] = field(default_factory=dict)


class LocalBridgeManager:
    """Server-side reverse WebSocket RPC hub allowing cloud Agent & Web UI to access authorized local PC folders."""

    def __init__(self) -> None:
        self.internal_secret = secrets.token_hex(24)
        self._clients: Dict[str, ConnectedPC] = {}

    def get_active_client(self) -> ConnectedPC | None:
        if not self._clients:
            return None
        # Return most recently connected active PC
        return list(self._clients.values())[-1]

    def get_status(self) -> Dict[str, Any]:
        c = self.get_active_client()
        if not c:
            return {"connected": False, "devices": []}
        return {
            "connected": True,
            "active_device": {
                "client_id": c.client_id,
                "device_name": c.device_name,
                "os_info": c.os_info,
                "allowed_dirs": c.allowed_dirs,
                "commands_enabled": c.commands_enabled,
                "connected_at": c.connected_at,
            },
            "devices": [
                {
                    "client_id": x.client_id,
                    "device_name": x.device_name,
                    "os_info": x.os_info,
                    "allowed_dirs": x.allowed_dirs,
                    "commands_enabled": x.commands_enabled,
                    "connected_at": x.connected_at,
                }
                for x in self._clients.values()
            ],
        }

    async def handle_websocket(self, websocket: WebSocket) -> None:
        await websocket.accept()
        client_id = str(uuid.uuid4())[:8]
        pc: ConnectedPC | None = None
        try:
            # Expect initial hello packet with device metadata
            raw_hello = await asyncio.wait_for(websocket.receive_text(), timeout=15.0)
            hello = json.loads(raw_hello)
            pc = ConnectedPC(
                client_id=client_id,
                websocket=websocket,
                device_name=str(hello.get("device_name") or "My-PC"),
                os_info=str(hello.get("os_info") or "Windows"),
                allowed_dirs=list(hello.get("allowed_dirs") or []),
                commands_enabled=bool(hello.get("commands_enabled", False)),
                connected_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
            self._clients[client_id] = pc
            await websocket.send_json({"type": "hello_ack", "client_id": client_id})

            while True:
                raw = await websocket.receive_text()
                msg = json.loads(raw)
                mtype = msg.get("type")
                if mtype == "ping":
                    await websocket.send_json({"type": "pong"})
                elif mtype == "rpc_response":
                    req_id = msg.get("id", "")
                    fut = pc.pending.pop(req_id, None)
                    if fut and not fut.done():
                        fut.set_result(msg)
        except (WebSocketDisconnect, asyncio.TimeoutError, Exception):
            pass
        finally:
            if pc:
                self._clients.pop(client_id, None)
                for fut in pc.pending.values():
                    if not fut.done():
                        fut.set_exception(RuntimeError("本地电脑连接已断开"))

    async def call_pc(self, method: str, params: Dict[str, Any], timeout: float = 25.0) -> Any:
        pc = self.get_active_client()
        if not pc:
            raise HTTPException(status_code=503, detail="当前没有在线的本地电脑桥接连接，请先在电脑运行 local_bridge.py")

        req_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        pc.pending[req_id] = fut

        try:
            await pc.websocket.send_json(
                {
                    "type": "rpc_request",
                    "id": req_id,
                    "method": method,
                    "params": params,
                }
            )
            resp = await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            pc.pending.pop(req_id, None)
            raise HTTPException(status_code=504, detail="等待本地电脑响应超时")

        if not resp.get("ok"):
            raise HTTPException(status_code=400, detail=resp.get("error") or "本地电脑执行请求失败")
        return resp.get("result")
