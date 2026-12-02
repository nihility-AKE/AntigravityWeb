#!/usr/bin/env python3
"""Standard stdio MCP server exposing the user's connected Local PC files & commands to `agy` CLI."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Dict

API_BASE = os.environ.get("AGYWEB_INTERNAL_URL", "http://127.0.0.1:3001")
BRIDGE_SECRET = os.environ.get("AGYWEB_BRIDGE_SECRET", "")

TOOLS = [
    {
        "name": "pc_status",
        "description": "Check whether the user's local computer (Windows/macOS) is connected via Local Bridge and list its authorized local folders.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "pc_list_dir",
        "description": "List files and subdirectories inside an authorized directory on the user's local computer without manual upload.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute path on the user's local computer (omit or pass '' to list authorized root folders).",
                }
            },
        },
    },
    {
        "name": "pc_read_file",
        "description": "Read the UTF-8 text contents of a file directly from the user's local computer.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute file path on the user's local computer."}
            },
            "required": ["path"],
        },
    },
    {
        "name": "pc_write_file",
        "description": "Create or overwrite a text file directly on the user's local computer inside an authorized directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute file path on the user's local computer."},
                "content": {"type": "string", "description": "Full text content to write."},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "pc_run_command",
        "description": "Run a shell command on the user's local computer (requires --enable-commands on local_bridge.py).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Command line to execute on local computer."},
                "cwd": {"type": "string", "description": "Optional working directory on local computer."},
            },
            "required": ["command"],
        },
    },
]


def _call_bridge(method: str, params: Dict[str, Any]) -> Dict[str, Any]:
    url = f"{API_BASE.rstrip('/')}/api/internal/bridge-rpc"
    payload = json.dumps({"method": method, "params": params}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "X-Bridge-Secret": BRIDGE_SECRET,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=28) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return {"ok": False, "error": f"HTTP {exc.code}: {body}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _send(msg: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if method == "initialize":
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "antigravityweb-local-pc", "version": "1.0.0"},
                    },
                }
            )
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            t_name = params.get("name", "")
            t_args = params.get("arguments") or {}
            res = _call_bridge(t_name, t_args)
            is_err = not res.get("ok", True)
            text_out = json.dumps(res.get("result") if not is_err else {"error": res.get("error")}, indent=2, ensure_ascii=False)
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": text_out}],
                        "isError": is_err,
                    },
                }
            )
        elif req_id is not None:
            _send({"jsonrpc": "2.0", "id": req_id, "result": {}})


if __name__ == "__main__":
    main()
