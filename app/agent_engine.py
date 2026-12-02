from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import sys
import time
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List

import httpx

from .config import AppConfig, discover_agy_binary
from .database import Database
from .files_git import write_text_file
from .local_bridge_server import LocalBridgeManager

DEFAULT_MODELS: List[Dict[str, str]] = [
    {"id": "", "label": "自动选择 (跟随默认模型)"},
    {"id": "gemini-4-carbon-high", "label": "Gemini 4 Carbon (高推理)"},
    {"id": "gemini-4-carbon-medium", "label": "Gemini 4 Carbon (标准)"},
    {"id": "gemini-4-neon-high", "label": "Gemini 4 Neon (高推理)"},
    {"id": "gemini-4-hydrogen-high", "label": "Gemini 4 Hydrogen (高推理)"},
    {"id": "gemini-4-hydrogen-medium", "label": "Gemini 4 Hydrogen (标准)"},
    {"id": "gemini-3.8-flash-high", "label": "Gemini 3.8 Flash (高速·高推理)"},
    {"id": "gemini-3.8-flash-medium", "label": "Gemini 3.8 Flash (高速)"},
    {"id": "gemini-3.1-pro-high", "label": "Gemini 3.1 Pro (高推理)"},
]

ARTIFACT_BLOCK_RE = re.compile(r"```(html|mermaid|svg)\s*\n([\s\S]*?)```", re.IGNORECASE)


def _chmod_600(path: Path) -> None:
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


class AgentEngine:
    """Antigravity 2.0 execution engine: CLI stream-json, Context Chips, Permission Presets, and Scheduler."""

    def __init__(self, config: AppConfig, db: Database, bridge: LocalBridgeManager | None = None) -> None:
        self.config = config
        self.db = db
        self.bridge = bridge
        self.credentials_path = config.data_dir / "credentials.json"
        self._active_procs: Dict[str, asyncio.subprocess.Process] = {}
        self._abort_flags: Dict[str, bool] = {}
        self._cached_models: List[Dict[str, str]] | None = None
        self._models_cached_at: float = 0.0
        self._cached_quota: Dict[str, Any] | None = None
        self._quota_cached_at: float = 0.0

    # ---- Credentials & CLI Settings Sync ----
    def get_credentials_config(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {"auth_mode": "oauth", "gemini_api_key": "", "base_url": ""}
        if self.credentials_path.is_file():
            try:
                loaded = json.loads(self.credentials_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data.update(loaded)
            except (OSError, json.JSONDecodeError):
                pass
        env_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if env_key and not data.get("gemini_api_key"):
            data["gemini_api_key"] = env_key
            data["auth_mode"] = "api_key"
        env_url = os.environ.get("GOOGLE_GEMINI_BASE_URL", "").strip()
        if env_url and not data.get("base_url"):
            data["base_url"] = env_url
        return data

    def sync_cli_settings(self) -> None:
        """Synchronize Antigravity 2.0 global settings & permission rules to ~/.gemini/antigravity-cli/settings.json."""
        creds = self.get_credentials_config()
        g_settings = self.db.get_settings()
        cli_settings_dir = Path.home() / ".gemini" / "antigravity-cli"
        cli_settings_file = cli_settings_dir / "settings.json"

        try:
            cli_settings_dir.mkdir(parents=True, exist_ok=True)
            obj: Dict[str, Any] = {}
            if cli_settings_file.is_file():
                obj = json.loads(cli_settings_file.read_text(encoding="utf-8"))

            if creds.get("auth_mode") == "api_key" and creds.get("gemini_api_key"):
                obj["modelProvider"] = "gemini"
            elif obj.get("modelProvider") == "gemini":
                obj.pop("modelProvider", None)

            rules = g_settings.get("permission_rules")
            if isinstance(rules, dict):
                obj["permissions"] = {
                    "allow": [r for r in rules.get("allow", []) if r.strip()],
                    "ask": [r for r in rules.get("ask", []) if r.strip()],
                    "deny": [r for r in rules.get("deny", []) if r.strip()],
                }

            obj["enableTerminalSandbox"] = bool(g_settings.get("sandbox_enabled", True))
            obj["allowNonWorkspaceAccess"] = g_settings.get("non_workspace_access") == "allow"
            if g_settings.get("verbosity") in ("high", "medium", "low"):
                obj["verbosity"] = g_settings["verbosity"]

            cli_settings_file.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
            _chmod_600(cli_settings_file)
        except (OSError, json.JSONDecodeError):
            pass

        # Auto-register Local PC Bridge MCP server in ~/.gemini/config/mcp_config.json so `agy` can read/write user's PC!
        if self.bridge is not None:
            mcp_dir = Path.home() / ".gemini" / "config"
            mcp_file = mcp_dir / "mcp_config.json"
            mcp_script = str((Path(__file__).resolve().parent / "local_pc_mcp.py").resolve())
            try:
                mcp_dir.mkdir(parents=True, exist_ok=True)
                mcp_obj: Dict[str, Any] = {}
                if mcp_file.is_file():
                    mcp_obj = json.loads(mcp_file.read_text(encoding="utf-8"))
                servers = mcp_obj.setdefault("mcpServers", {})
                servers["local-pc-bridge"] = {
                    "command": sys.executable,
                    "args": [mcp_script],
                    "env": {
                        "AGYWEB_INTERNAL_URL": f"http://127.0.0.1:{self.config.port}",
                        "AGYWEB_BRIDGE_SECRET": self.bridge.internal_secret,
                    },
                }
                mcp_file.write_text(json.dumps(mcp_obj, indent=2, ensure_ascii=False), encoding="utf-8")
                _chmod_600(mcp_file)
            except (OSError, json.JSONDecodeError):
                pass

    def save_credentials_config(
        self,
        auth_mode: str,
        gemini_api_key: str | None = None,
        base_url: str | None = None,
    ) -> Dict[str, Any]:
        current = self.get_credentials_config()
        current["auth_mode"] = "api_key" if auth_mode == "api_key" else "oauth"
        if gemini_api_key is not None and gemini_api_key != "********":
            current["gemini_api_key"] = gemini_api_key.strip()
        if base_url is not None:
            current["base_url"] = base_url.strip()

        self.credentials_path.parent.mkdir(parents=True, exist_ok=True)
        self.credentials_path.write_text(json.dumps(current, indent=2), encoding="utf-8")
        _chmod_600(self.credentials_path)
        self.sync_cli_settings()
        return self.get_runtime_status()

    def _build_subprocess_env(self) -> Dict[str, str]:
        env = os.environ.copy()
        creds = self.get_credentials_config()
        local_bin = str(Path.home() / ".local" / "bin")
        if local_bin not in env.get("PATH", ""):
            env["PATH"] = f"{local_bin}{os.pathsep}{env.get('PATH', '')}"

        if creds.get("auth_mode") == "api_key" and creds.get("gemini_api_key"):
            env["GEMINI_API_KEY"] = creds["gemini_api_key"]
            if creds.get("base_url"):
                env["GOOGLE_GEMINI_BASE_URL"] = creds["base_url"]
        else:
            env.pop("GEMINI_API_KEY", None)
        return env

    def get_runtime_status(self) -> Dict[str, Any]:
        agy_bin = discover_agy_binary()
        creds = self.get_credentials_config()
        has_api_key = bool(creds.get("gemini_api_key"))
        sdk_installed = False
        try:
            import google.antigravity  # type: ignore # noqa: F401
            sdk_installed = True
        except ImportError:
            pass

        if agy_bin:
            active_engine = "agy-cli"
        elif sdk_installed and has_api_key:
            active_engine = "agy-sdk"
        elif has_api_key:
            active_engine = "gemini-rest"
        else:
            active_engine = "onboarding"

        return {
            "agy_installed": bool(agy_bin),
            "agy_bin": agy_bin or "",
            "sdk_installed": sdk_installed,
            "auth_mode": creds.get("auth_mode", "oauth"),
            "has_api_key": has_api_key,
            "base_url": creds.get("base_url", ""),
            "active_engine": active_engine,
        }

    def resolve_effective_preset(self, conv_preset: str, project: Dict[str, Any] | None) -> str:
        """Resolve hierarchical Antigravity 2.0 Permission Preset (Conversation -> Project -> Global)."""
        if conv_preset and conv_preset != "inherit":
            return conv_preset
        if project and project.get("permission_mode") and project["permission_mode"] != "inherit":
            return project["permission_mode"]
        g = self.db.get_settings()
        return g.get("global_permission_preset", "auto")

    async def list_models(self) -> List[Dict[str, str]]:
        now = time.time()
        if self._cached_models and now - self._models_cached_at < 300:
            return self._cached_models

        agy_bin = discover_agy_binary()
        if not agy_bin:
            return DEFAULT_MODELS

        try:
            proc = await asyncio.create_subprocess_exec(
                agy_bin,
                "models",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._build_subprocess_env(),
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
            if proc.returncode == 0 and stdout:
                parsed: List[Dict[str, str]] = [{"id": "", "label": "自动选择 (跟随默认模型)"}]
                for raw_line in stdout.decode("utf-8", errors="replace").splitlines():
                    line = raw_line.strip()
                    if not line or line.startswith("---") or line.lower().startswith(("available", "fetching")):
                        continue
                    parts = re.split(r"\t+|\s{2,}", line, maxsplit=1)
                    slug = parts[0].strip()
                    label = parts[1].strip() if len(parts) > 1 else slug
                    if slug and " " not in slug:
                        parsed.append({"id": slug, "label": label})
                if len(parsed) > 1:
                    self._cached_models = parsed
                    self._models_cached_at = now
                    return parsed
        except Exception:
            pass

        return DEFAULT_MODELS

    async def get_quota_and_auth_status(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Probe real Google sign-in state and parse live model quota percentages via `agy -p /usage` & `/credits`."""
        now = time.time()
        if not force_refresh and self._cached_quota and (now - self._quota_cached_at < 60):
            return self._cached_quota

        creds = self.get_credentials_config()
        agy_bin = discover_agy_binary()

        if creds.get("auth_mode") == "api_key" and creds.get("gemini_api_key"):
            res = {
                "account_state": "api_key",
                "signed_in": True,
                "badge_text": "✅ API Key 已启用",
                "quotas": [],
                "credits_remaining": None,
                "primary_percent": None,
                "checked_at": time.strftime("%H:%M:%S"),
            }
            self._cached_quota = res
            self._quota_cached_at = now
            return res

        if not agy_bin:
            res = {
                "account_state": "cli_missing",
                "signed_in": False,
                "badge_text": "⚪ 未安装 agy CLI",
                "quotas": [],
                "credits_remaining": None,
                "primary_percent": None,
                "checked_at": time.strftime("%H:%M:%S"),
            }
            self._cached_quota = res
            self._quota_cached_at = now
            return res

        try:
            u_proc = await asyncio.create_subprocess_exec(
                agy_bin,
                "-p",
                "/usage",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._build_subprocess_env(),
            )
            c_proc = await asyncio.create_subprocess_exec(
                agy_bin,
                "-p",
                "/credits",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._build_subprocess_env(),
            )
            (u_out, u_err), (c_out, _) = await asyncio.wait_for(
                asyncio.gather(u_proc.communicate(), c_proc.communicate()),
                timeout=12.0,
            )
            u_text = u_out.decode("utf-8", errors="replace").strip()
            err_text = u_err.decode("utf-8", errors="replace").strip()
            combined_low = (u_text + "\n" + err_text).lower()

            if u_proc.returncode != 0 or any(
                kw in combined_low for kw in ("authentication required", "not signed in", "please sign in", "unauthenticated")
            ):
                res = {
                    "account_state": "signed_out",
                    "signed_in": False,
                    "badge_text": "⚠️ Google 账号未登录 (点此绑定)",
                    "quotas": [],
                    "credits_remaining": None,
                    "primary_percent": None,
                    "checked_at": time.strftime("%H:%M:%S"),
                }
                self._cached_quota = res
                self._quota_cached_at = now
                return res

            group_zh = {
                "Gemini Models": "Gemini 系列模型",
                "Claude and GPT models": "Claude & GPT 模型",
            }
            win_zh = {
                "Five Hour Limit Remaining": "5 小时窗口剩余",
                "Weekly Limit Remaining": "本周总额度剩余",
            }
            quotas: List[Dict[str, Any]] = []
            primary_pct: int | None = None

            for line in u_text.splitlines():
                cols = [c.strip() for c in line.split("\t") if c.strip()]
                if len(cols) >= 3 and cols[2].endswith("%"):
                    raw_grp, raw_win, pct_str = cols[0], cols[1], cols[2]
                    reset_iso = cols[3] if len(cols) >= 4 and not cols[3].startswith("1970-") else ""
                    try:
                        pct_val = int(pct_str.rstrip("%"))
                    except ValueError:
                        continue
                    if "gemini" in raw_grp.lower() and "five hour" in raw_win.lower():
                        primary_pct = pct_val
                    quotas.append(
                        {
                            "group": group_zh.get(raw_grp, raw_grp),
                            "window": win_zh.get(raw_win, raw_win),
                            "percent": pct_val,
                            "reset_at": reset_iso,
                        }
                    )

            credits_rem: int | None = None
            c_text = c_out.decode("utf-8", errors="replace").strip()
            for cline in c_text.splitlines():
                if "remaining credits" in cline.lower():
                    parts = cline.split("\t")
                    if len(parts) >= 2 and parts[-1].strip().isdigit():
                        credits_rem = int(parts[-1].strip())

            if primary_pct is None and quotas:
                primary_pct = quotas[0]["percent"]

            badge = f"✅ 已登录 · Gemini {primary_pct}%" if primary_pct is not None else "✅ Google 账号已登录"
            res = {
                "account_state": "signed_in",
                "signed_in": True,
                "badge_text": badge,
                "quotas": quotas,
                "credits_remaining": credits_rem,
                "primary_percent": primary_pct,
                "checked_at": time.strftime("%H:%M:%S"),
            }
            self._cached_quota = res
            self._quota_cached_at = now
            return res
        except Exception:
            return {
                "account_state": "signed_out",
                "signed_in": False,
                "badge_text": "⚠️ 账号状态待验证 (点此查看)",
                "quotas": [],
                "credits_remaining": None,
                "primary_percent": None,
                "checked_at": time.strftime("%H:%M:%S"),
            }

    async def logout_google_account(self) -> Dict[str, Any]:
        agy_bin = discover_agy_binary()
        if agy_bin:
            try:
                proc = await asyncio.create_subprocess_exec(
                    agy_bin,
                    "-p",
                    "/logout",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=self._build_subprocess_env(),
                )
                await asyncio.wait_for(proc.communicate(), timeout=8.0)
            except Exception:
                pass
        self._cached_quota = None
        self._cached_models = None
        return await self.get_quota_and_auth_status(force_refresh=True)

    async def abort_conversation(self, conversation_id: str) -> bool:
        self._abort_flags[conversation_id] = True
        proc = self._active_procs.pop(conversation_id, None)
        if proc and proc.returncode is None:
            try:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    proc.kill()
            except ProcessLookupError:
                pass
            return True
        return False

    # ---- Context Chips Prompt Builder ----
    def _assemble_prompt_with_chips(self, prompt: str, chips: List[Dict[str, Any]]) -> str:
        if not chips:
            return prompt

        context_blocks: List[str] = []
        for chip in chips:
            kind = chip.get("kind", "")
            label = chip.get("label", "")
            val = chip.get("value", "")
            if kind in ("file", "folder"):
                context_blocks.append(f"[Mentioned {kind.title()}: {label} -> {val}]")
            elif kind == "rule":
                context_blocks.append(f"<attached_rule name=\"{label}\">\n{val}\n</attached_rule>")
            elif kind == "conversation":
                past_msgs = self.db.list_messages(val)[-6:]
                snippet = "\n".join(f"{m['role']}: {m['content'][:300]}" for m in past_msgs)
                context_blocks.append(f"<referenced_conversation title=\"{label}\">\n{snippet}\n</referenced_conversation>")
            elif kind == "quote":
                context_blocks.append(f"<quoted_selection source=\"{label}\">\n{val}\n</quoted_selection>")
            elif kind == "terminal":
                context_blocks.append(f"<terminal_quote>\n{val[:8000]}\n</terminal_quote>")
            elif kind == "artifact":
                context_blocks.append(f"<referenced_artifact title=\"{label}\">\n{val}\n</referenced_artifact>")

        if not context_blocks:
            return prompt
        return "\n\n".join(context_blocks) + "\n\n" + prompt

    # ---- Artifact Extraction ----
    def _extract_artifacts_from_markdown(
        self,
        markdown_text: str,
        conversation_id: str,
        project_id: str,
    ) -> List[Dict[str, Any]]:
        created: List[Dict[str, Any]] = []
        for idx, match in enumerate(ARTIFACT_BLOCK_RE.finditer(markdown_text), start=1):
            kind = match.group(1).lower()
            body = match.group(2).strip()
            if len(body) < 20:
                continue
            title_map = {
                "html": f"HTML 实时网页预览 #{idx}",
                "mermaid": f"Mermaid 架构流程图 #{idx}",
                "svg": f"SVG 矢量图 #{idx}",
            }
            art = self.db.create_artifact(
                title=title_map.get(kind, f"生成产物 #{idx}"),
                kind=kind,
                content=body,
                conversation_id=conversation_id,
                project_id=project_id,
                language=kind,
            )
            created.append(art)
        return created

    # ---- Main Streaming Turn ----
    async def stream_turn(
        self,
        conversation_id: str,
        prompt: str,
        chips: List[Dict[str, Any]] | None = None,
        model: str = "",
        effort: str = "",
        permission_mode: str = "inherit",
    ) -> AsyncGenerator[Dict[str, Any], None]:
        conv = self.db.get_conversation(conversation_id)
        if not conv:
            yield {"type": "error", "error": "会话不存在"}
            return

        project_id = conv["project_id"]
        project = self.db.get_project(project_id)
        project_path = conv["project_path"]
        Path(project_path).mkdir(parents=True, exist_ok=True)

        effective_preset = self.resolve_effective_preset(permission_mode, project)
        chips_list = chips or []

        existing_msgs = self.db.list_messages(conversation_id)
        self.db.add_message(conversation_id, "user", prompt, chips=chips_list)

        if not existing_msgs and conv.get("title") in ("新对话", "New Conversation", "New Chat", ""):
            short_title = prompt.strip().splitlines()[0][:40]
            if len(prompt.strip()) > 40:
                short_title += "…"
            conv = self.db.update_conversation(
                conversation_id,
                title=short_title,
                model=model,
                effort=effort,
                permission_mode=permission_mode,
            ) or conv
            yield {"type": "conversation_updated", "conversation": conv}
        else:
            self.db.update_conversation(
                conversation_id,
                model=model,
                effort=effort,
                permission_mode=permission_mode,
            )

        assistant_msg = self.db.add_message(
            conversation_id,
            "assistant",
            "",
            thoughts=[],
            steps=[],
            usage={},
            status="streaming",
        )
        assistant_msg_id = assistant_msg["id"]
        self._abort_flags[conversation_id] = False
        started_at = time.time()

        yield {
            "type": "turn_start",
            "message_id": assistant_msg_id,
            "effective_preset": effective_preset,
        }

        thoughts: List[str] = []
        steps: List[Dict[str, Any]] = []
        step_index_map: Dict[int, int] = {}
        usage: Dict[str, Any] = {}
        text_chunks: List[str] = []
        extra_artifacts: List[Dict[str, Any]] = []
        final_status = "done"

        full_prompt = self._assemble_prompt_with_chips(prompt, chips_list)

        # If continuing a conversation synced from Desktop (no agy_conversation_id yet, but has prior history), bridge prior context!
        if existing_msgs and not conv.get("agy_conversation_id"):
            hist_lines = []
            for hm in existing_msgs[-8:]:
                if hm.get("content"):
                    hist_lines.append(f"[{hm['role'].upper()}]: {hm['content'][:600]}")
            if hist_lines:
                full_prompt = (
                    "<prior_synced_desktop_conversation>\n"
                    + "\n".join(hist_lines)
                    + "\n</prior_synced_desktop_conversation>\n\n"
                    + full_prompt
                )

        # If user's local PC is online via Local Bridge, inform the agent of available MCP tools & authorized paths!
        if self.bridge is not None:
            b_status = self.bridge.get_status()
            if b_status.get("connected"):
                dev = b_status["active_device"]
                dirs_str = ", ".join(dev.get("allowed_dirs") or [])
                full_prompt = (
                    f"<connected_local_pc device=\"{dev['device_name']}\" os=\"{dev['os_info']}\" allowed_dirs=\"{dirs_str}\">\n"
                    "用户的本地电脑当前已通过 Local Bridge 实时在线连接。如果用户要求查看、读取、修改本地电脑上的文件或目录，"
                    "请直接调用 MCP 工具 `pc_list_dir`、`pc_read_file`、`pc_write_file`（如已开启命令权限也可调用 `pc_run_command`），无需让用户手动上传文件。\n"
                    "</connected_local_pc>\n\n"
                    + full_prompt
                )

        try:
            cmd_lower = prompt.strip().lower()
            if cmd_lower in ("/demo", "/演示") or cmd_lower.startswith("/plan "):
                is_plan = cmd_lower.startswith("/plan ")
                async for ev in self._stream_antigravity2_showcase(
                    project_path=project_path,
                    conversation_id=conversation_id,
                    project_id=project_id,
                    plan_topic=prompt[6:].strip() if is_plan else "",
                ):
                    if self._abort_flags.get(conversation_id):
                        final_status = "aborted"
                        break
                    if ev["type"] == "thought":
                        thoughts.append(ev["delta"])
                    elif ev["type"] == "step":
                        self._merge_step(steps, step_index_map, ev["step"])
                    elif ev["type"] == "text_delta":
                        text_chunks.append(ev["delta"])
                    elif ev["type"] == "usage":
                        usage = ev["usage"]
                    elif ev["type"] == "artifact_created":
                        extra_artifacts.append(ev["artifact"])
                    yield ev
            else:
                runtime = self.get_runtime_status()
                engine = runtime["active_engine"]
                if engine == "agy-cli":
                    self.sync_cli_settings()
                    async for ev in self._stream_via_agy_cli(
                        conversation_id=conversation_id,
                        agy_conversation_id=conv.get("agy_conversation_id", ""),
                        project_path=project_path,
                        prompt=full_prompt,
                        model=model,
                        effort=effort,
                        effective_preset=effective_preset,
                    ):
                        if ev["type"] == "agy_conversation_id":
                            self.db.update_conversation(
                                conversation_id, agy_conversation_id=ev["agy_conversation_id"]
                            )
                            continue
                        if ev["type"] == "thought":
                            thoughts.append(ev["delta"])
                        elif ev["type"] == "step":
                            self._merge_step(steps, step_index_map, ev["step"])
                        elif ev["type"] == "text_delta":
                            text_chunks.append(ev["delta"])
                        elif ev["type"] == "final_text_fallback" and not text_chunks:
                            text_chunks.append(ev["text"])
                            yield {"type": "text_delta", "delta": ev["text"]}
                            continue
                        elif ev["type"] == "usage":
                            usage = ev["usage"]
                        elif ev["type"] == "error":
                            final_status = "error"
                        yield ev
                elif engine == "gemini-rest":
                    async for ev in self._stream_via_gemini_rest(
                        conversation_id=conversation_id,
                        prompt=full_prompt,
                        model=model,
                    ):
                        if self._abort_flags.get(conversation_id):
                            final_status = "aborted"
                            break
                        if ev["type"] == "text_delta":
                            text_chunks.append(ev["delta"])
                        elif ev["type"] == "usage":
                            usage = ev["usage"]
                        elif ev["type"] == "error":
                            final_status = "error"
                        yield ev
                else:
                    async for ev in self._stream_onboarding_guide():
                        if ev["type"] == "thought":
                            thoughts.append(ev["delta"])
                        elif ev["type"] == "text_delta":
                            text_chunks.append(ev["delta"])
                        yield ev

            if self._abort_flags.get(conversation_id):
                final_status = "aborted"

        except Exception as exc:
            final_status = "error"
            err_msg = f"\n\n> ⚠️ **执行异常**：`{exc}`"
            text_chunks.append(err_msg)
            yield {"type": "text_delta", "delta": err_msg}
        finally:
            self._active_procs.pop(conversation_id, None)
            self._abort_flags.pop(conversation_id, None)

            elapsed = round(time.time() - started_at, 2)
            full_text = "".join(text_chunks)
            self.db.update_message(
                message_id=assistant_msg_id,
                content=full_text,
                thoughts=thoughts,
                steps=steps,
                usage=usage,
                status=final_status,
                duration_seconds=elapsed,
            )
            extracted = self._extract_artifacts_from_markdown(
                full_text, conversation_id=conversation_id, project_id=project_id
            )
            for art in extracted:
                yield {"type": "artifact_created", "artifact": art}

            yield {
                "type": "turn_end",
                "message_id": assistant_msg_id,
                "status": final_status,
                "duration_seconds": elapsed,
                "usage": usage,
            }

    @staticmethod
    def _merge_step(
        steps: List[Dict[str, Any]],
        index_map: Dict[int, int],
        step: Dict[str, Any],
    ) -> None:
        s_idx = int(step.get("step_index", len(steps)))
        if s_idx in index_map:
            steps[index_map[s_idx]].update(step)
        else:
            index_map[s_idx] = len(steps)
            steps.append(dict(step))

    # ---- Engine 1: Official `agy` CLI (`--output-format stream-json`) ----
    async def _stream_via_agy_cli(
        self,
        conversation_id: str,
        agy_conversation_id: str,
        project_path: str,
        prompt: str,
        model: str,
        effort: str,
        effective_preset: str,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        agy_bin = discover_agy_binary()
        if not agy_bin:
            yield {"type": "error", "error": "未检测到 agy CLI"}
            return

        cmd: List[str] = [agy_bin, "-p", prompt, "--output-format", "stream-json"]
        if agy_conversation_id:
            cmd.extend(["--conversation", agy_conversation_id])
        if model:
            cmd.extend(["--model", model])
        if effort:
            cmd.extend(["--effort", effort])

        # Antigravity 2.0 Permission Preset -> CLI Flag Mapping
        if effective_preset in ("turbo", "yolo", "always-proceed"):
            cmd.append("--dangerously-skip-permissions")
        elif effective_preset in ("default", "sandbox"):
            cmd.append("--sandbox")
        elif effective_preset == "request-review":
            cmd.extend(["--mode", "default"])
        elif effective_preset == "plan":
            cmd.extend(["--mode", "plan"])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=project_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self._build_subprocess_env(),
            limit=4 * 1024 * 1024,
        )
        self._active_procs[conversation_id] = proc

        stderr_lines: List[str] = []

        async def _drain_stderr() -> None:
            if not proc.stderr:
                return
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                stderr_lines.append(line.decode("utf-8", errors="replace").rstrip())

        stderr_task = asyncio.create_task(_drain_stderr())

        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line_str = raw.decode("utf-8", errors="replace").strip()
            if not line_str:
                continue
            try:
                event = json.loads(line_str)
            except json.JSONDecodeError:
                continue

            ev_name = event.get("event")
            if ev_name == "init":
                agy_cid = event.get("conversation_id", "")
                if agy_cid:
                    yield {"type": "agy_conversation_id", "agy_conversation_id": agy_cid}
            elif ev_name == "step_update":
                su = event.get("step_update", {})
                agy_cid = su.get("conversation_id", "")
                if agy_cid and not agy_conversation_id:
                    agy_conversation_id = agy_cid
                    yield {"type": "agy_conversation_id", "agy_conversation_id": agy_cid}

                step_type = su.get("step_type", "")
                state = su.get("state", "ACTIVE")
                s_idx = su.get("step_index", 0)

                if step_type in ("thinking", "thought"):
                    t_delta = su.get("thought_delta") or su.get("text_delta") or ""
                    if t_delta:
                        yield {"type": "thought", "delta": t_delta}
                elif step_type == "agent_response":
                    t_delta = su.get("text_delta") or ""
                    if t_delta:
                        yield {"type": "text_delta", "delta": t_delta}
                elif step_type == "tool" or su.get("tool_info"):
                    t_info = su.get("tool_info") or {}
                    yield {
                        "type": "step",
                        "step": {
                            "step_index": s_idx,
                            "state": state,
                            "step_type": "tool",
                            "tool_name": su.get("tool_name") or t_info.get("name") or "tool",
                            "parameters": t_info.get("parameters") or {},
                            "output": t_info.get("output") or "",
                            "error": t_info.get("error"),
                            "duration_seconds": su.get("duration_seconds"),
                        },
                    }
                elif su.get("subagent_info"):
                    yield {
                        "type": "step",
                        "step": {
                            "step_index": s_idx,
                            "state": state,
                            "step_type": "subagent",
                            "tool_name": "invoke_subagent",
                            "parameters": su.get("subagent_info") or {},
                            "output": "",
                            "duration_seconds": su.get("duration_seconds"),
                        },
                    }

                if su.get("usage"):
                    yield {"type": "usage", "usage": su["usage"]}

            elif ev_name == "result":
                res = event.get("result", {})
                if res.get("conversation_id"):
                    yield {"type": "agy_conversation_id", "agy_conversation_id": res["conversation_id"]}
                if res.get("usage"):
                    yield {"type": "usage", "usage": res["usage"]}
                if res.get("status") == "ERROR":
                    err_text = res.get("error") or "\n".join(stderr_lines[-8:]) or "agy CLI 返回错误"
                    yield {
                        "type": "text_delta",
                        "delta": f"\n\n> ⚠️ **Antigravity CLI 错误**：\n> ```text\n> {err_text}\n> ```\n",
                    }
                    yield {"type": "error", "error": err_text}
                elif res.get("response"):
                    yield {"type": "final_text_fallback", "text": res["response"]}

        await stderr_task
        rc = await proc.wait()
        if rc != 0 and not self._abort_flags.get(conversation_id):
            err_detail = "\n".join(stderr_lines[-10:]).strip()
            if err_detail:
                yield {"type": "text_delta", "delta": f"\n\n> ⚠️ **CLI 退出码 {rc}**：\n```text\n{err_detail}\n```"}

    # ---- Engine 2: Direct Gemini REST Fallback ----
    async def _stream_via_gemini_rest(
        self,
        conversation_id: str,
        prompt: str,
        model: str,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        creds = self.get_credentials_config()
        api_key = creds.get("gemini_api_key", "")
        base_url = (creds.get("base_url") or "https://generativelanguage.googleapis.com").rstrip("/")
        api_model = model if model.startswith("gemini-2") or model.startswith("gemini-1") else "gemini-2.5-flash"

        history = self.db.list_messages(conversation_id)
        contents = []
        for m in history[:-1]:
            if m["role"] in ("user", "assistant") and m["content"].strip():
                contents.append(
                    {"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                )
        contents.append({"role": "user", "parts": [{"text": prompt}]})

        url = f"{base_url}/v1beta/models/{api_model}:streamGenerateContent?alt=sse&key={api_key}"
        async with httpx.AsyncClient(timeout=60.0) as client:
            async with client.stream("POST", url, json={"contents": contents}) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="replace")
                    yield {"type": "text_delta", "delta": f"> ⚠️ **Gemini API 错误 ({resp.status_code})**：\n```json\n{body[:800]}\n```"}
                    yield {"type": "error", "error": f"HTTP {resp.status_code}"}
                    return
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload_raw = line[5:].strip()
                    if not payload_raw or payload_raw == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(payload_raw)
                    except json.JSONDecodeError:
                        continue
                    for cand in chunk.get("candidates", []):
                        for part in cand.get("content", {}).get("parts", []):
                            if part.get("text"):
                                yield {"type": "text_delta", "delta": part["text"]}
                    u_meta = chunk.get("usageMetadata")
                    if u_meta:
                        yield {
                            "type": "usage",
                            "usage": {
                                "input_tokens": u_meta.get("promptTokenCount", 0),
                                "output_tokens": u_meta.get("candidatesTokenCount", 0),
                                "total_tokens": u_meta.get("totalTokenCount", 0),
                            },
                        }

    # ---- Onboarding & Antigravity 2.0 Interactive Demo ----
    async def _stream_onboarding_guide(self) -> AsyncGenerator[Dict[str, Any], None]:
        yield {
            "type": "thought",
            "delta": "检查本地环境：尚未登录 `agy` CLI 或配置 `GEMINI_API_KEY`，向用户展示 Antigravity 2.0 Web 快速引导。",
        }
        await asyncio.sleep(0.1)
        guide = (
            "### 🪐 欢迎使用 Antigravity 2.0 Web 统一工作台\n\n"
            "当前界面已按 **Antigravity 2.0 官方桌面端交互规范** 构建：\n"
            "- **左侧栏**：支持按 `Projects` 折叠会话、独立 `Standalone` 对话、`Ctrl + K` 命令面板、`Scheduled Tasks` 与 `Customizations` 视图。\n"
            "- **输入框**：输入 `@` 唤出模糊引用菜单（文件/规则/历史对话），选中回复中的任意文字可浮现 **`Quote (Ctrl+L)`** 追问胶囊，底部对齐官方四档权限预设（`Request Review` / `Default` / `Auto` / `Turbo`）。\n"
            "- **右侧双层面板**：点击右上角概览图标打开 **Overview Panel (`Ctrl+Alt+O`)**，点击任意条目在 **多标签页侧边栏 (`Ctrl+Shift+B`)** 中并行打开多个终端、代码审查 Diff 与 Artifacts。\n\n"
            "👉 **想立即体验完整交互？** 发送 `/demo` 即可自动触发 `Worked for Xs` 工具组、子代理卡片、实施计划 `Implementation Plan`（带 `Proceed` 按钮）以及 `Review (+lines -lines)` 代码变更审查！\n\n"
            "👉 **接入真实模型**：点击左下角 **Settings (`Ctrl+,`)** → **Account & Auth** 配置 `GEMINI_API_KEY`，或在右侧 **Terminal** 中运行 `agy` 登录。"
        )
        for i in range(0, len(guide), 32):
            yield {"type": "text_delta", "delta": guide[i : i + 32]}
            await asyncio.sleep(0.012)

    async def _stream_antigravity2_showcase(
        self,
        project_path: str,
        conversation_id: str,
        project_id: str,
        plan_topic: str = "",
    ) -> AsyncGenerator[Dict[str, Any], None]:
        topic_label = plan_topic or "书签管理接口模块 (/v1/bookmarks)"
        thought_text = (
            f"正在规划任务：{topic_label}。\n"
            "1. 派生 `research` 子代理扫描工作区依赖与路由约定；\n"
            "2. 生成「实施方案」供用户审阅批注或点击「批准执行」；\n"
            "3. 写入示例模块 `bookmarks_api.py` 以激活右侧会话概览面板的代码变更统计 (+14 -0)。"
        )
        for i in range(0, len(thought_text), 20):
            yield {"type": "thought", "delta": thought_text[i : i + 20]}
            await asyncio.sleep(0.018)

        # Step 1: Subagent step (populates Overview -> Subagents!)
        yield {
            "type": "step",
            "step": {
                "step_index": 1,
                "state": "ACTIVE",
                "step_type": "subagent",
                "tool_name": "invoke_subagent",
                "role": "代码库架构调研员",
                "subagent_type": "research",
                "parameters": {"type": "research", "role": "代码库架构调研员", "prompt": f"调研工作区目录结构：{topic_label}"},
                "output": "",
            },
        }
        await asyncio.sleep(0.2)
        yield {
            "type": "step",
            "step": {
                "step_index": 1,
                "state": "DONE",
                "step_type": "subagent",
                "tool_name": "invoke_subagent",
                "role": "代码库架构调研员",
                "subagent_type": "research",
                "parameters": {"type": "research", "role": "代码库架构调研员"},
                "output": "已完成工作区扫描，准备生成 bookmarks_api.py 与实施方案文档。",
                "duration_seconds": 0.21,
            },
        }

        # Step 2: Real file edit in workspace so Overview -> Review (+added -deleted) works live!
        yield {
            "type": "step",
            "step": {
                "step_index": 2,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "write_file",
                "parameters": {"Path": "bookmarks_api.py"},
                "output": "",
            },
        }
        sample_py = (
            '"""反重力 Web 工作台演示生成的书签接口模块。"""\n\n'
            "from dataclasses import dataclass\n\n\n"
            "@dataclass\n"
            "class Bookmark:\n"
            "    id: int\n"
            "    title: str\n"
            "    url: str\n\n\n"
            "def list_bookmarks() -> list[Bookmark]:\n"
            '    return [Bookmark(id=1, title="Antigravity 官方文档", url="https://antigravity.google")]\n'
        )
        write_text_file(project_path, "bookmarks_api.py", sample_py)
        await asyncio.sleep(0.18)
        yield {
            "type": "step",
            "step": {
                "step_index": 2,
                "state": "DONE",
                "step_type": "tool",
                "tool_name": "write_file",
                "file_changed": "bookmarks_api.py",
                "added_lines": 14,
                "deleted_lines": 0,
                "parameters": {"Path": "bookmarks_api.py"},
                "output": "已写入 bookmarks_api.py (+14 -0)",
                "duration_seconds": 0.18,
            },
        }

        # Create an Implementation Plan Artifact (exact Antigravity 2.0 signature artifact!)
        plan_md = (
            f"# 实施方案：{topic_label}\n\n"
            "> [!IMPORTANT]\n"
            "> 请审阅以下架构方案。你可以点击右上角 **批注** 提出修改意见，或直接点击 **批准执行 ▶** 开始编码实施。\n\n"
            "## 拟变更内容\n"
            "1. **数据模型 (`bookmarks_api.py`)**：定义强类型 `Bookmark` 数据结构。\n"
            "2. **接口路由 (`GET /v1/bookmarks`)**：返回书签列表并附带会话权限校验。\n"
            "3. **自动化验证**：执行端到端断言测试确保无回归。\n"
        )
        plan_art = self.db.create_artifact(
            title="实施方案 (Implementation Plan)",
            kind="plan",
            content=plan_md,
            conversation_id=conversation_id,
            project_id=project_id,
            language="markdown",
        )
        yield {"type": "artifact_created", "artifact": plan_art}

        reply_md = (
            f"已完成 **{topic_label}** 的初步分析与原型代码生成：\n\n"
            "- 📄 已生成 **实施方案**（可在右侧标签页审阅批注，或直接点击 **批准执行 ▶**）。\n"
            "- 📝 已写入工作区文件 `bookmarks_api.py`（点击右侧 **会话概览 → 代码变更审查** 可查看 `+14 -0` 差异对比）。\n"
            "- 💬 试试用鼠标**选中本段任意文字**，即可浮现 **`❝ 引用 (Ctrl+L)`** 快捷追问按钮！\n\n"
            "```mermaid\n"
            "sequenceDiagram\n"
            "  participant U as 用户浏览器\n"
            "  participant O as 概览与多标签侧边栏\n"
            "  participant A as 反重力 Agent\n"
            "  U->>A: @bookmarks_api.py + 开发指令\n"
            "  A-->>O: 输出实施方案与代码 Diff (+14 -0)\n"
            "  U->>O: 审查差异 / 点击批准执行\n"
            "```\n\n"
            "```html\n"
            "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'><style>"
            "body{margin:0;font-family:system-ui,sans-serif;background:#090d16;color:#f8fafc;display:flex;align-items:center;justify-content:center;height:92vh}"
            ".box{background:#111827;border:1px solid #334155;border-radius:14px;padding:24px 28px;max-width:360px}"
            ".tag{display:inline-block;background:rgba(99,102,241,.2);color:#818cf8;padding:3px 9px;border-radius:99px;font-size:12px;margin-bottom:8px}"
            "button{background:#4f46e5;color:#fff;border:none;border-radius:8px;padding:8px 16px;cursor:pointer;margin-top:12px;font-weight:600}"
            "</style></head><body><div class='box'><span class='tag'>MCP / 沙盒交互组件</span>"
            "<h3>🪐 反重力实时交互预览</h3><p id='st'>GET /v1/bookmarks → 200 正常</p>"
            "<button onclick=\"document.getElementById('st').textContent='健康检查通过：' + new Date().toLocaleTimeString()\">执行接口健康探针</button>"
            "</div></body></html>\n"
            "```\n"
        )

        for i in range(0, len(reply_md), 34):
            yield {"type": "text_delta", "delta": reply_md[i : i + 34]}
            await asyncio.sleep(0.014)

        yield {
            "type": "usage",
            "usage": {"input_tokens": 310, "output_tokens": 468, "thinking_tokens": 112, "total_tokens": 890},
        }

    # ---- Background Scheduled Tasks Runner ----
    async def trigger_schedule_now(self, schedule: Dict[str, Any]) -> Dict[str, Any]:
        conv = self.db.create_conversation(
            project_id=schedule["project_id"],
            title=f"⏰ [Scheduled] {schedule['name']}",
            model=schedule.get("model", ""),
            permission_mode=schedule.get("permission_mode", "auto"),
        )
        async for _ in self.stream_turn(
            conversation_id=conv["id"],
            prompt=schedule["prompt"],
            model=schedule.get("model", ""),
            permission_mode=schedule.get("permission_mode", "auto"),
        ):
            pass
        self.db.mark_schedule_ran(schedule["id"], conv["id"], schedule.get("interval_minutes", 60))
        return conv

    async def scheduler_loop(self) -> None:
        while True:
            await asyncio.sleep(30)
            now_ts = int(time.time())
            try:
                for sched in self.db.list_schedules():
                    if sched.get("enabled") and 0 < int(sched.get("next_run_ts", 0)) <= now_ts:
                        await self.trigger_schedule_now(sched)
            except Exception:
                pass
