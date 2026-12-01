from __future__ import annotations

import os
import platform
import shutil
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(dotenv_path: Path) -> None:
    """Lightweight .env loader with zero external dependencies."""
    if not dotenv_path.is_file():
        return
    try:
        for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


_load_dotenv(BASE_DIR / ".env")


def discover_agy_binary() -> str | None:
    """Locate the `agy` CLI binary across common Linux, macOS, and Windows paths."""
    explicit = os.environ.get("AGY_BIN", "").strip()
    if explicit and Path(explicit).is_file():
        return str(Path(explicit))

    found = shutil.which("agy")
    if found:
        return found

    home = Path.home()
    candidates = [
        home / ".local" / "bin" / "agy",
        home / ".gemini" / "antigravity" / "bin" / "agy",
        Path("/usr/local/bin/agy"),
        Path("/usr/bin/agy"),
    ]
    if platform.system() == "Windows":
        local_app = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
        roaming_app = Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming")))
        candidates = [
            local_app / "agy" / "bin" / "agy.exe",
            home / ".local" / "bin" / "agy.exe",
            home / ".local" / "bin" / "agy.cmd",
            home / ".gemini" / "antigravity" / "bin" / "agy.exe",
            roaming_app / "Antigravity" / "bin" / "agy.exe",
            roaming_app / "Antigravity" / "bin" / "agy.cmd",
            local_app / "Programs" / "antigravity" / "bin" / "agy.exe",
            local_app / "Programs" / "antigravity" / "agy.exe",
        ] + candidates

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


@dataclass
class AppConfig:
    host: str
    port: int
    session_days: int
    data_dir: Path
    projects_root: Path
    db_path: Path
    auth_path: Path
    initial_password_file: Path

    @classmethod
    def from_env(cls) -> "AppConfig":
        host = os.environ.get("AGYWEB_HOST", "127.0.0.1").strip() or "127.0.0.1"
        try:
            port = int(os.environ.get("AGYWEB_PORT", "3001"))
        except ValueError:
            port = 3001
        try:
            session_days = max(1, int(os.environ.get("AGYWEB_SESSION_DAYS", "14")))
        except ValueError:
            session_days = 14

        raw_data_dir = os.environ.get("AGYWEB_DATA_DIR", "").strip()
        if raw_data_dir:
            data_dir = Path(raw_data_dir).expanduser().resolve()
        elif platform.system() == "Linux" and os.environ.get("AGYWEB_SYSTEM_INSTALL") == "1":
            data_dir = (Path.home() / ".agyweb").resolve()
        else:
            data_dir = (BASE_DIR / ".agyweb-data").resolve()

        raw_projects = os.environ.get("AGYWEB_PROJECTS_ROOT", "").strip()
        if raw_projects:
            projects_root = Path(raw_projects).expanduser().resolve()
        elif platform.system() == "Linux" and os.environ.get("AGYWEB_SYSTEM_INSTALL") == "1":
            projects_root = (Path.home() / "projects").resolve()
        else:
            projects_root = (BASE_DIR / "projects").resolve()

        data_dir.mkdir(parents=True, exist_ok=True)
        projects_root.mkdir(parents=True, exist_ok=True)

        return cls(
            host=host,
            port=port,
            session_days=session_days,
            data_dir=data_dir,
            projects_root=projects_root,
            db_path=data_dir / "agyweb.sqlite3",
            auth_path=data_dir / "auth.json",
            initial_password_file=data_dir / "initial_password.txt",
        )


CONFIG = AppConfig.from_env()
