from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import struct
from pathlib import Path

from fastapi import WebSocket, WebSocketDisconnect


def _set_posix_winsize(fd: int, rows: int, cols: int) -> None:
    try:
        import fcntl
        import termios

        winsize = struct.pack("HHHH", max(1, rows), max(1, cols), 0, 0)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
    except Exception:
        pass


async def handle_terminal_websocket(websocket: WebSocket, cwd_str: str) -> None:
    """Interactive WebSocket terminal: full POSIX PTY on Linux/macOS, interactive shell bridge on Windows."""
    cwd = Path(cwd_str).resolve()
    cwd.mkdir(parents=True, exist_ok=True)

    if platform.system() != "Windows":
        await _run_posix_pty(websocket, str(cwd))
    else:
        await _run_windows_shell(websocket, str(cwd))


async def _run_posix_pty(websocket: WebSocket, cwd: str) -> None:
    import pty

    master_fd, slave_fd = pty.openpty()
    _set_posix_winsize(master_fd, 28, 100)

    shell = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
    env = os.environ.copy()
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    local_bin = str(Path.home() / ".local" / "bin")
    if local_bin not in env.get("PATH", ""):
        env["PATH"] = f"{local_bin}:{env.get('PATH', '')}"

    proc = await asyncio.create_subprocess_exec(
        shell,
        "-l",
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        cwd=cwd,
        env=env,
        start_new_session=True,
    )
    os.close(slave_fd)

    loop = asyncio.get_running_loop()
    out_queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    def _on_readable() -> None:
        try:
            data = os.read(master_fd, 8192)
            if data:
                out_queue.put_nowait(data)
            else:
                loop.remove_reader(master_fd)
                out_queue.put_nowait(None)
        except OSError:
            loop.remove_reader(master_fd)
            out_queue.put_nowait(None)

    loop.add_reader(master_fd, _on_readable)

    async def _pump_output() -> None:
        while True:
            chunk = await out_queue.get()
            if chunk is None:
                break
            await websocket.send_json(
                {"type": "output", "data": chunk.decode("utf-8", errors="replace")}
            )

    pump_task = asyncio.create_task(_pump_output())
    try:
        while True:
            raw_msg = await websocket.receive_text()
            try:
                msg = json.loads(raw_msg)
            except json.JSONDecodeError:
                msg = {"type": "input", "data": raw_msg}

            mtype = msg.get("type")
            if mtype == "input":
                data = msg.get("data", "")
                if data:
                    os.write(master_fd, data.encode("utf-8"))
            elif mtype == "resize":
                cols = int(msg.get("cols", 100))
                rows = int(msg.get("rows", 28))
                _set_posix_winsize(master_fd, rows, cols)
    except WebSocketDisconnect:
        pass
    finally:
        pump_task.cancel()
        try:
            loop.remove_reader(master_fd)
        except Exception:
            pass
        try:
            os.close(master_fd)
        except OSError:
            pass
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass


async def _run_windows_shell(websocket: WebSocket, cwd: str) -> None:
    """Line/command interactive PowerShell bridge for Windows preview environments without pywinpty."""
    shell = shutil.which("pwsh") or shutil.which("powershell") or "cmd.exe"
    args = [shell, "-NoLogo", "-NoExit", "-Command", "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8"]
    if shell.lower().endswith("cmd.exe"):
        args = [shell]

    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=cwd,
    )

    banner = (
        f"\x1b[36m[AntigravityWeb Terminal]\x1b[0m Connected ({Path(shell).name} @ {cwd})\r\n"
        "\x1b[90m提示：部署到 Linux 服务器后将自动启用完整 POSIX PTY (支持 vim / htop / agy 交互式界面)。\x1b[0m\r\nPS > "
    )
    await websocket.send_json({"type": "output", "data": banner})

    async def _pump_stdout() -> None:
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(2048)
            if not chunk:
                break
            text = chunk.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\n", "\r\n")
            await websocket.send_json({"type": "output", "data": text})

    pump_task = asyncio.create_task(_pump_stdout())
    line_buf = ""
    try:
        while True:
            raw_msg = await websocket.receive_text()
            try:
                msg = json.loads(raw_msg)
            except json.JSONDecodeError:
                msg = {"type": "input", "data": raw_msg}

            if msg.get("type") != "input":
                continue
            chars = msg.get("data", "")
            for ch in chars:
                if ch in ("\r", "\n"):
                    await websocket.send_json({"type": "output", "data": "\r\n"})
                    if proc.stdin:
                        cmd_to_send = line_buf + "\n"
                        proc.stdin.write(cmd_to_send.encode("utf-8"))
                        await proc.stdin.drain()
                    line_buf = ""
                elif ch in ("\x7f", "\b"):
                    if line_buf:
                        line_buf = line_buf[:-1]
                        await websocket.send_json({"type": "output", "data": "\b \b"})
                elif ch == "\x03":  # Ctrl+C
                    line_buf = ""
                    await websocket.send_json({"type": "output", "data": "^C\r\nPS > "})
                elif ch >= " " or ch == "\t":
                    line_buf += ch
                    await websocket.send_json({"type": "output", "data": ch})
    except WebSocketDisconnect:
        pass
    finally:
        pump_task.cancel()
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
