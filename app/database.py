from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


DEFAULT_GLOBAL_SETTINGS: Dict[str, Any] = {
    "interface_layout": "software-engineering",  # 'software-engineering' | 'knowledge-work'
    "global_permission_preset": "auto",          # 'request-review' | 'default' | 'auto' | 'turbo'
    "queued_messages": "queue",                  # 'queue' | 'send-immediately'
    "sandbox_enabled": True,
    "non_workspace_access": "deny",              # 'allow' | 'ask' | 'deny'
    "verbosity": "high",                         # 'high' | 'medium' | 'low'
    "permission_rules": {
        "allow": ["command(git status)", "command(git diff)"],
        "ask": ["command(git push)"],
        "deny": ["write_file(.env)"],
    },
    "overview_sections": {
        "subagents": True,
        "tasks": True,
        "artifacts": True,
        "modified_files": True,
        "uploads": True,
    },
}


class Database:
    """Thread-safe SQLite database supporting Antigravity 2.0 projects, standalone chats, schedules, and settings."""

    def __init__(self, db_path: Path, default_projects_root: Path) -> None:
        self.db_path = db_path
        self.default_projects_root = default_projects_root
        self._lock = threading.RLock()
        self._init_schema()
        self._seed_defaults()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _ensure_column(self, conn: sqlite3.Connection, table: str, col: str, col_def: str) -> None:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    path TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL DEFAULT '',
                    default_model TEXT NOT NULL DEFAULT '',
                    permission_mode TEXT NOT NULL DEFAULT 'inherit',
                    is_standalone INTEGER NOT NULL DEFAULT 0,
                    sandbox_mode TEXT NOT NULL DEFAULT 'inherit',
                    non_workspace_access TEXT NOT NULL DEFAULT 'inherit',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    agy_conversation_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    model TEXT NOT NULL DEFAULT '',
                    effort TEXT NOT NULL DEFAULT '',
                    permission_mode TEXT NOT NULL DEFAULT 'inherit',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    uploads_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    chips_json TEXT NOT NULL DEFAULT '[]',
                    thoughts_json TEXT NOT NULL DEFAULT '[]',
                    steps_json TEXT NOT NULL DEFAULT '[]',
                    usage_json TEXT NOT NULL DEFAULT '{}',
                    duration_seconds REAL NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'done',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT,
                    project_id TEXT,
                    title TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    language TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    comments_json TEXT NOT NULL DEFAULT '[]',
                    file_path TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE SET NULL,
                    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS schedules (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    interval_minutes INTEGER NOT NULL DEFAULT 60,
                    model TEXT NOT NULL DEFAULT '',
                    permission_mode TEXT NOT NULL DEFAULT 'auto',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    last_run_at TEXT NOT NULL DEFAULT '',
                    next_run_ts INTEGER NOT NULL DEFAULT 0,
                    last_conversation_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_conv_project ON conversations(project_id, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, created_at ASC);
                CREATE INDEX IF NOT EXISTS idx_art_project ON artifacts(project_id, updated_at DESC);
                """
            )
            # Safe forward migrations for existing databases
            self._ensure_column(conn, "projects", "is_standalone", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "projects", "sandbox_mode", "TEXT NOT NULL DEFAULT 'inherit'")
            self._ensure_column(conn, "projects", "non_workspace_access", "TEXT NOT NULL DEFAULT 'inherit'")
            self._ensure_column(conn, "conversations", "uploads_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(conn, "messages", "chips_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(conn, "messages", "duration_seconds", "REAL NOT NULL DEFAULT 0")
            self._ensure_column(conn, "artifacts", "comments_json", "TEXT NOT NULL DEFAULT '[]'")

    def _seed_defaults(self) -> None:
        now = _now_iso()
        with self._lock, self._connect() as conn:
            # 1. Seed standalone scratch workspace
            standalone_row = conn.execute("SELECT id FROM projects WHERE is_standalone = 1 LIMIT 1").fetchone()
            if not standalone_row:
                scratch_dir = (self.db_path.parent / "standalone-scratch").resolve()
                scratch_dir.mkdir(parents=True, exist_ok=True)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO projects
                    (id, name, path, description, default_model, permission_mode, is_standalone, sandbox_mode, non_workspace_access, created_at, updated_at)
                    VALUES (?, ?, ?, ?, '', 'inherit', 1, 'inherit', 'inherit', ?, ?)
                    """,
                    ("standalone", "Standalone Scratch", str(scratch_dir), "独立临时对话空间", now, now),
                )

            # 2. Ensure at least one user project exists
            proj_row = conn.execute("SELECT id FROM projects WHERE is_standalone = 0 LIMIT 1").fetchone()
            if not proj_row:
                default_dir = (self.default_projects_root / "default-workspace").resolve()
                default_dir.mkdir(parents=True, exist_ok=True)
                readme = default_dir / "WELCOME.md"
                if not readme.exists():
                    readme.write_text(
                        "# Default Antigravity Workspace\n\n"
                        "欢迎使用 **Antigravity 2.0 Web**！支持 `@` 引用文件/规则、划词 `Quote (Ctrl+L)`、右侧 Overview 概览面板与多标签页工作区。\n",
                        encoding="utf-8",
                    )
                conn.execute(
                    """
                    INSERT INTO projects
                    (id, name, path, description, default_model, permission_mode, is_standalone, sandbox_mode, non_workspace_access, created_at, updated_at)
                    VALUES (?, ?, ?, ?, '', 'inherit', 0, 'inherit', 'inherit', ?, ?)
                    """,
                    (str(uuid.uuid4()), "Default Workspace", str(default_dir), "默认工程目录", now, now),
                )

            # 3. Seed default global settings where missing
            existing_keys = {r["key"] for r in conn.execute("SELECT key FROM settings").fetchall()}
            for k, v in DEFAULT_GLOBAL_SETTINGS.items():
                if k not in existing_keys:
                    conn.execute(
                        "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                        (k, json.dumps(v, ensure_ascii=False), now),
                    )

    # ---- Settings ----
    def get_settings(self) -> Dict[str, Any]:
        merged = json.loads(json.dumps(DEFAULT_GLOBAL_SETTINGS))
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
        for r in rows:
            try:
                merged[r["key"]] = json.loads(r["value_json"])
            except json.JSONDecodeError:
                merged[r["key"]] = r["value_json"]
        return merged

    def update_settings(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        now = _now_iso()
        with self._lock, self._connect() as conn:
            for k, v in updates.items():
                conn.execute(
                    """
                    INSERT INTO settings (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                    """,
                    (k, json.dumps(v, ensure_ascii=False), now),
                )
        return self.get_settings()

    # ---- Projects ----
    def get_standalone_project(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE is_standalone = 1 LIMIT 1").fetchone()
        return dict(row)

    def list_projects(self, include_standalone: bool = False) -> List[Dict[str, Any]]:
        where_sql = "" if include_standalone else "WHERE is_standalone = 0"
        with self._lock, self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM projects {where_sql} ORDER BY updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get_project(self, project_id: str) -> Dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return dict(row) if row else None

    def create_project(
        self,
        name: str,
        path_str: str | None = None,
        description: str = "",
        permission_mode: str = "inherit",
    ) -> Dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("项目名称不能为空")

        if path_str and path_str.strip():
            target_path = Path(path_str.strip()).expanduser().resolve()
        else:
            slug = "".join(c if c.isalnum() or c in ("-", "_") else "-" for c in clean_name).strip("-")
            slug = slug or f"project-{int(time.time())}"
            target_path = (self.default_projects_root / slug).resolve()

        target_path.mkdir(parents=True, exist_ok=True)
        now = _now_iso()
        pid = str(uuid.uuid4())
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM projects WHERE path = ?", (str(target_path),)).fetchone()
            if existing:
                return dict(existing)
            conn.execute(
                """
                INSERT INTO projects
                (id, name, path, description, default_model, permission_mode, is_standalone, sandbox_mode, non_workspace_access, created_at, updated_at)
                VALUES (?, ?, ?, ?, '', ?, 0, 'inherit', 'inherit', ?, ?)
                """,
                (pid, clean_name, str(target_path), description.strip(), permission_mode, now, now),
            )
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
        return dict(row)

    def update_project(self, project_id: str, **fields: Any) -> Dict[str, Any] | None:
        allowed = {"name", "description", "default_model", "permission_mode", "sandbox_mode", "non_workspace_access"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return self.get_project(project_id)
        updates["updated_at"] = _now_iso()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [project_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE projects SET {set_clause} WHERE id = ?", params)
        return self.get_project(project_id)

    def delete_project(self, project_id: str) -> bool:
        proj = self.get_project(project_id)
        if not proj or proj.get("is_standalone"):
            raise ValueError("独立临时空间不可删除")
        with self._lock, self._connect() as conn:
            count = conn.execute("SELECT COUNT(*) AS c FROM projects WHERE is_standalone = 0").fetchone()["c"]
            if count <= 1:
                raise ValueError("至少需要保留一个工程工作区")
            cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            return cur.rowcount > 0

    # ---- Conversations ----
    def list_conversations(
        self,
        project_id: str | None = None,
        query: str | None = None,
        include_archived: bool = False,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if project_id:
            clauses.append("c.project_id = ?")
            params.append(project_id)
        if not include_archived:
            clauses.append("c.archived = 0")
        if query and query.strip():
            q = f"%{query.strip()}%"
            clauses.append(
                "(c.title LIKE ? OR EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id AND m.content LIKE ?))"
            )
            params.extend([q, q])

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"""
            SELECT c.*, p.name AS project_name, p.path AS project_path, p.is_standalone AS is_standalone
            FROM conversations c
            JOIN projects p ON p.id = c.project_id
            {where_sql}
            ORDER BY c.pinned DESC, c.updated_at DESC
        """
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["uploads"] = json.loads(d.pop("uploads_json", "[]") or "[]")
            out.append(d)
        return out

    def create_conversation(
        self,
        project_id: str | None = None,
        title: str = "New Conversation",
        model: str = "",
        effort: str = "",
        permission_mode: str = "inherit",
        standalone: bool = False,
    ) -> Dict[str, Any]:
        if standalone or not project_id:
            project = self.get_standalone_project()
        else:
            project = self.get_project(project_id)
        if not project:
            raise ValueError("关联项目不存在")

        cid = str(uuid.uuid4())
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO conversations
                (id, project_id, agy_conversation_id, title, model, effort, permission_mode, pinned, archived, total_tokens, uploads_json, created_at, updated_at)
                VALUES (?, ?, '', ?, ?, ?, ?, 0, 0, 0, '[]', ?, ?)
                """,
                (cid, project["id"], title.strip() or "New Conversation", model, effort, permission_mode, now, now),
            )
            if not project.get("is_standalone"):
                conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project["id"]))
        return self.get_conversation(cid)  # type: ignore[return-value]

    def get_conversation(self, conversation_id: str) -> Dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT c.*, p.name AS project_name, p.path AS project_path, p.is_standalone AS is_standalone
                FROM conversations c JOIN projects p ON p.id = c.project_id
                WHERE c.id = ?
                """,
                (conversation_id,),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["uploads"] = json.loads(d.pop("uploads_json", "[]") or "[]")
        return d

    def record_conversation_uploads(self, conversation_id: str, filenames: List[str]) -> None:
        conv = self.get_conversation(conversation_id)
        if not conv:
            return
        cur = list(conv.get("uploads", []))
        for fn in filenames:
            if fn not in cur:
                cur.append(fn)
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE conversations SET uploads_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(cur, ensure_ascii=False), _now_iso(), conversation_id),
            )

    def update_conversation(self, conversation_id: str, **fields: Any) -> Dict[str, Any] | None:
        allowed = {"title", "agy_conversation_id", "model", "effort", "permission_mode", "pinned", "archived", "total_tokens"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return self.get_conversation(conversation_id)
        updates["updated_at"] = _now_iso()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [conversation_id]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE conversations SET {set_clause} WHERE id = ?", params)
        return self.get_conversation(conversation_id)

    def delete_conversation(self, conversation_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
            return cur.rowcount > 0

    # ---- Messages ----
    def list_messages(self, conversation_id: str) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE conversation_id = ? ORDER BY created_at ASC",
                (conversation_id,),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["chips"] = json.loads(item.pop("chips_json", "[]") or "[]")
            item["thoughts"] = json.loads(item.pop("thoughts_json") or "[]")
            item["steps"] = json.loads(item.pop("steps_json") or "[]")
            item["usage"] = json.loads(item.pop("usage_json") or "{}")
            out.append(item)
        return out

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        chips: List[Dict[str, Any]] | None = None,
        thoughts: List[str] | None = None,
        steps: List[Dict[str, Any]] | None = None,
        usage: Dict[str, Any] | None = None,
        duration_seconds: float = 0.0,
        status: str = "done",
        message_id: str | None = None,
    ) -> Dict[str, Any]:
        mid = message_id or str(uuid.uuid4())
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO messages
                (id, conversation_id, role, content, chips_json, thoughts_json, steps_json, usage_json, duration_seconds, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    conversation_id,
                    role,
                    content,
                    json.dumps(chips or [], ensure_ascii=False),
                    json.dumps(thoughts or [], ensure_ascii=False),
                    json.dumps(steps or [], ensure_ascii=False),
                    json.dumps(usage or {}, ensure_ascii=False),
                    duration_seconds,
                    status,
                    now,
                ),
            )
            conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
        return {
            "id": mid,
            "conversation_id": conversation_id,
            "role": role,
            "content": content,
            "chips": chips or [],
            "thoughts": thoughts or [],
            "steps": steps or [],
            "usage": usage or {},
            "duration_seconds": duration_seconds,
            "status": status,
            "created_at": now,
        }

    def update_message(
        self,
        message_id: str,
        content: str,
        thoughts: List[str],
        steps: List[Dict[str, Any]],
        usage: Dict[str, Any],
        status: str,
        duration_seconds: float = 0.0,
    ) -> None:
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE messages
                SET content = ?, thoughts_json = ?, steps_json = ?, usage_json = ?, duration_seconds = ?, status = ?
                WHERE id = ?
                """,
                (
                    content,
                    json.dumps(thoughts, ensure_ascii=False),
                    json.dumps(steps, ensure_ascii=False),
                    json.dumps(usage, ensure_ascii=False),
                    round(duration_seconds, 2),
                    status,
                    message_id,
                ),
            )
            row = conn.execute("SELECT conversation_id FROM messages WHERE id = ?", (message_id,)).fetchone()
            if row:
                total_tok = int(usage.get("total_tokens", 0) or 0)
                if total_tok > 0:
                    conn.execute(
                        "UPDATE conversations SET updated_at = ?, total_tokens = ? WHERE id = ?",
                        (now, total_tok, row["conversation_id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE conversations SET updated_at = ? WHERE id = ?",
                        (now, row["conversation_id"]),
                    )

    # ---- Artifacts & Review Comments ----
    def create_artifact(
        self,
        title: str,
        kind: str,
        content: str,
        conversation_id: str | None = None,
        project_id: str | None = None,
        language: str = "",
        file_path: str = "",
    ) -> Dict[str, Any]:
        aid = str(uuid.uuid4())
        now = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO artifacts
                (id, conversation_id, project_id, title, kind, language, content, comments_json, file_path, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?)
                """,
                (aid, conversation_id, project_id, title, kind, language, content, file_path, now, now),
            )
            row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (aid,)).fetchone()
        d = dict(row)
        d["comments"] = json.loads(d.pop("comments_json", "[]") or "[]")
        return d

    def add_artifact_comment(self, artifact_id: str, quote: str, comment: str) -> Dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
            if not row:
                return None
            comments = json.loads(row["comments_json"] or "[]")
            comments.append({"id": str(uuid.uuid4()), "quote": quote, "comment": comment, "created_at": _now_iso()})
            conn.execute(
                "UPDATE artifacts SET comments_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(comments, ensure_ascii=False), _now_iso(), artifact_id),
            )
            updated = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        d = dict(updated)
        d["comments"] = json.loads(d.pop("comments_json", "[]") or "[]")
        return d

    def list_artifacts(
        self,
        project_id: str | None = None,
        conversation_id: str | None = None,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if project_id:
            clauses.append("project_id = ?")
            params.append(project_id)
        if conversation_id:
            clauses.append("conversation_id = ?")
            params.append(conversation_id)
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM artifacts {where_sql} ORDER BY updated_at DESC LIMIT 100",
                params,
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["comments"] = json.loads(d.pop("comments_json", "[]") or "[]")
            out.append(d)
        return out

    def delete_artifact(self, artifact_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM artifacts WHERE id = ?", (artifact_id,))
            return cur.rowcount > 0

    # ---- Scheduled Tasks ----
    def list_schedules(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.*, p.name AS project_name
                FROM schedules s JOIN projects p ON p.id = s.project_id
                ORDER BY s.created_at DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def create_schedule(
        self,
        project_id: str,
        name: str,
        prompt: str,
        interval_minutes: int = 60,
        model: str = "",
        permission_mode: str = "auto",
    ) -> Dict[str, Any]:
        sid = str(uuid.uuid4())
        now = _now_iso()
        mins = max(1, int(interval_minutes))
        next_ts = int(time.time()) + mins * 60
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO schedules
                (id, project_id, name, prompt, interval_minutes, model, permission_mode, enabled, last_run_at, next_run_ts, last_conversation_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, '', ?, '', ?)
                """,
                (sid, project_id, name.strip(), prompt.strip(), mins, model, permission_mode, next_ts, now),
            )
            row = conn.execute(
                "SELECT s.*, p.name AS project_name FROM schedules s JOIN projects p ON p.id = s.project_id WHERE s.id = ?",
                (sid,),
            ).fetchone()
        return dict(row)

    def toggle_schedule(self, schedule_id: str, enabled: bool) -> Dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            next_ts = int(time.time()) + 60 if enabled else 0
            conn.execute(
                "UPDATE schedules SET enabled = ?, next_run_ts = CASE WHEN ? = 1 THEN ? ELSE next_run_ts END WHERE id = ?",
                (1 if enabled else 0, 1 if enabled else 0, next_ts, schedule_id),
            )
            row = conn.execute(
                "SELECT s.*, p.name AS project_name FROM schedules s JOIN projects p ON p.id = s.project_id WHERE s.id = ?",
                (schedule_id,),
            ).fetchone()
        return dict(row) if row else None

    def mark_schedule_ran(self, schedule_id: str, conversation_id: str, interval_minutes: int) -> None:
        now = _now_iso()
        next_ts = int(time.time()) + max(1, interval_minutes) * 60
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE schedules SET last_run_at = ?, next_run_ts = ?, last_conversation_id = ? WHERE id = ?",
                (now, next_ts, conversation_id, schedule_id),
            )

    def delete_schedule(self, schedule_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
            return cur.rowcount > 0

    # ---- Desktop Conversation Sync ----
    def upsert_desktop_conversations(self, device_name: str, items: List[Dict[str, Any]]) -> Dict[str, int]:
        """Incrementally import/update conversations synced from user's local Antigravity desktop client."""
        sync_dir = (self.default_projects_root / "pc-desktop-sync").resolve()
        sync_dir.mkdir(parents=True, exist_ok=True)
        proj = self.create_project(
            name=f"💻 本地电脑同步 ({device_name})",
            path_str=str(sync_dir),
            description="从本地电脑桌面端自动增量同步的历史对话（可直接在此续聊）",
        )
        proj_id = proj["id"]
        imported_convs = 0
        imported_msgs = 0

        with self._lock, self._connect() as conn:
            for conv_item in items:
                ext_id = str(conv_item.get("id") or "").strip()
                if not ext_id:
                    continue
                cid = f"pcsync-{ext_id}"
                title = (conv_item.get("title") or "桌面同步对话").strip()[:80]
                updated_at = conv_item.get("updated_at") or _now_iso()
                created_at = conv_item.get("created_at") or updated_at
                msgs = conv_item.get("messages") or []

                existing = conn.execute("SELECT id FROM conversations WHERE id = ?", (cid,)).fetchone()
                if not existing:
                    conn.execute(
                        """
                        INSERT INTO conversations
                        (id, project_id, agy_conversation_id, title, model, effort, permission_mode, pinned, archived, total_tokens, uploads_json, created_at, updated_at)
                        VALUES (?, ?, '', ?, '', '', 'inherit', 0, 0, 0, '[]', ?, ?)
                        """,
                        (cid, proj_id, title, created_at, updated_at),
                    )
                    imported_convs += 1
                else:
                    conn.execute(
                        "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                        (title, updated_at, cid),
                    )

                for idx, m in enumerate(msgs):
                    mid = f"{cid}-m-{m.get('step_index', idx)}"
                    m_exists = conn.execute("SELECT id FROM messages WHERE id = ?", (mid,)).fetchone()
                    if not m_exists:
                        conn.execute(
                            """
                            INSERT INTO messages
                            (id, conversation_id, role, content, chips_json, thoughts_json, steps_json, usage_json, duration_seconds, status, created_at)
                            VALUES (?, ?, ?, ?, '[]', ?, '[]', '{}', 0, 'done', ?)
                            """,
                            (
                                mid,
                                cid,
                                m.get("role", "user"),
                                m.get("content", ""),
                                json.dumps([m["thinking"]] if m.get("thinking") else [], ensure_ascii=False),
                                m.get("created_at") or updated_at,
                            ),
                        )
                        imported_msgs += 1

        return {"conversations_added": imported_convs, "messages_added": imported_msgs}
