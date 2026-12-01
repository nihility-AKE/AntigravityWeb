from __future__ import annotations

import asyncio
import os
import platform
import re
import urllib.parse
from typing import Any, Dict

import httpx

from .config import AppConfig, discover_agy_binary

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07")
OAUTH_URL_RE = re.compile(r"https://[^\s\"'<>]+")


class OAuthWizardManager:
    """Graphical Google Account OAuth wizard bridging `agy` CLI Remote OAuth & localhost callbacks."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._proc: asyncio.subprocess.Process | None = None
        self._pty_master_fd: int | None = None
        self._reader_task: asyncio.Task | None = None
        self._state: str = "idle"  # idle | cli_missing | starting | awaiting_code | completed | error
        self._auth_url: str = ""
        self._log_buffer: str = ""
        self._message: str = ""

    def _append_log(self, chunk: str) -> None:
        cleaned = ANSI_ESCAPE_RE.sub("", chunk).replace("\r\n", "\n").replace("\r", "\n")
        self._log_buffer = (self._log_buffer + cleaned)[-4000:]
        for match in OAUTH_URL_RE.finditer(cleaned):
            url = match.group(0).rstrip(".,);]")
            if any(k in url.lower() for k in ("google.com", "oauth", "auth", "accounts.", "antigravity")):
                self._auth_url = url
                if self._state == "starting":
                    self._state = "awaiting_code"
                    self._message = "已生成 Google 授权链接，请点击打开完成登录，并将获得的授权码或回调网址粘贴到下方。"

        low = self._log_buffer.lower()
        if any(p in low for p in ("successfully authenticated", "signed in as", "logged in", "authentication complete")):
            self._state = "completed"
            self._message = "Google 账号授权成功！服务器已保存登录凭证。"

    def get_status(self) -> Dict[str, Any]:
        agy_bin = discover_agy_binary()
        if self._proc and self._proc.returncode is not None and self._state in ("starting", "awaiting_code"):
            if self._proc.returncode == 0:
                self._state = "completed"
                self._message = "Google 账号授权流程已完成！"
            else:
                self._state = "error"
                self._message = f"登录进程已退出 (退出码 {self._proc.returncode})，请查看下方日志或重试。"

        return {
            "agy_installed": bool(agy_bin),
            "agy_bin": agy_bin or "",
            "state": self._state,
            "auth_url": self._auth_url,
            "message": self._message,
            "log": self._log_buffer.strip(),
        }

    async def cancel(self) -> Dict[str, Any]:
        if self._reader_task:
            self._reader_task.cancel()
            self._reader_task = None
        if self._pty_master_fd is not None:
            try:
                os.close(self._pty_master_fd)
            except OSError:
                pass
            self._pty_master_fd = None
        if self._proc and self._proc.returncode is None:
            try:
                self._proc.terminate()
            except ProcessLookupError:
                pass
        self._proc = None
        self._state = "idle"
        self._auth_url = ""
        self._message = "已取消当前授权向导。"
        return self.get_status()

    async def start(self) -> Dict[str, Any]:
        await self.cancel()
        agy_bin = discover_agy_binary()
        if not agy_bin:
            self._state = "cli_missing"
            self._message = (
                "当前机器尚未检测到官方 agy CLI。部署到 Ubuntu/Debian VPS 执行 install.sh 时会自动安装；"
                "若在本地机器使用，请先安装 agy CLI 或直接切换为下方的「Gemini API Key 免交互模式」。"
            )
            self._log_buffer = "提示：Linux 安装命令 -> curl -fsSL https://antigravity.google/cli/install.sh | bash"
            return self.get_status()

        self._state = "starting"
        self._auth_url = ""
        self._log_buffer = ""
        self._message = "正在启动 agy OAuth 授权会话并提取登录链接…"

        env = os.environ.copy()
        # Force headless / SSH remote OAuth URL mode so agy prints the URL instead of failing to open X11 browser
        env["SSH_CONNECTION"] = "127.0.0.1 52000 127.0.0.1 22"
        env["BROWSER"] = "echo"
        env["TERM"] = "xterm-256color"
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        env.pop("GEMINI_API_KEY", None)

        if platform.system() != "Windows":
            await self._start_posix_pty(agy_bin, env)
        else:
            await self._start_pipe_proc(agy_bin, env)

        # Wait briefly for CLI to emit initial OAuth link or menu
        for _ in range(12):
            await asyncio.sleep(0.2)
            if self._auth_url or (self._proc and self._proc.returncode is not None):
                break

        if self._state == "starting":
            self._state = "awaiting_code"
            if not self._auth_url:
                self._message = "授权会话已启动。若下方日志显示选项菜单，可点击「发送回车确认」生成 Google 登录链接。"

        return self.get_status()

    async def _start_posix_pty(self, agy_bin: str, env: Dict[str, str]) -> None:
        import pty

        master_fd, slave_fd = pty.openpty()
        self._pty_master_fd = master_fd
        self._proc = await asyncio.create_subprocess_exec(
            agy_bin,
            "acp",
            "--login",
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            env=env,
            start_new_session=True,
        )
        os.close(slave_fd)

        loop = asyncio.get_running_loop()

        def _on_data() -> None:
            if self._pty_master_fd is None:
                return
            try:
                raw = os.read(self._pty_master_fd, 4096)
                if raw:
                    self._append_log(raw.decode("utf-8", errors="replace"))
                else:
                    loop.remove_reader(master_fd)
            except OSError:
                try:
                    loop.remove_reader(master_fd)
                except Exception:
                    pass

        loop.add_reader(master_fd, _on_data)

    async def _start_pipe_proc(self, agy_bin: str, env: Dict[str, str]) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            agy_bin,
            "acp",
            "--login",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )

        async def _pump() -> None:
            assert self._proc is not None and self._proc.stdout is not None
            while True:
                chunk = await self._proc.stdout.read(1024)
                if not chunk:
                    break
                self._append_log(chunk.decode("utf-8", errors="replace"))

        self._reader_task = asyncio.create_task(_pump())

    async def submit(self, code_or_url: str) -> Dict[str, Any]:
        val = (code_or_url or "").strip()

        # Case 1: User pasted a full http://localhost:<PORT>/... redirect URL from their browser
        if val.startswith("http://localhost:") or val.startswith("http://127.0.0.1:"):
            parsed = urllib.parse.urlparse(val)
            if parsed.hostname in ("localhost", "127.0.0.1") and parsed.port and parsed.port != self.config.port:
                relay_url = urllib.parse.urlunparse(
                    parsed._replace(netloc=f"127.0.0.1:{parsed.port}")
                )
                try:
                    async with httpx.AsyncClient(timeout=8.0) as client:
                        resp = await client.get(relay_url, follow_redirects=True)
                    self._append_log(f"\n[已在本机中继回调 URL -> HTTP {resp.status_code}]\n")
                    if resp.status_code < 400:
                        self._state = "completed"
                        self._message = "已成功通过回调链接完成 Google 账号绑定！"
                except Exception as exc:
                    # Also try extracting ?code= in case CLI expects code on stdin
                    qs = urllib.parse.parse_qs(parsed.query)
                    extracted_code = (qs.get("code") or [""])[0]
                    if extracted_code:
                        await self._write_input(extracted_code + "\n")
                    else:
                        self._message = f"回调中继失败: {exc}"
                await asyncio.sleep(0.8)
                return self.get_status()

        # Case 2: Send authorization code (or Enter key when val == "__ENTER__") to active CLI stdin/PTY
        payload = "\r" if val == "__ENTER__" else (val + "\r")
        await self._write_input(payload)
        await asyncio.sleep(1.0)
        return self.get_status()

    async def _write_input(self, text: str) -> None:
        data = text.encode("utf-8")
        if self._pty_master_fd is not None:
            try:
                os.write(self._pty_master_fd, data)
            except OSError:
                pass
        elif self._proc and self._proc.stdin:
            try:
                self._proc.stdin.write(data)
                await self._proc.stdin.drain()
            except Exception:
                pass
