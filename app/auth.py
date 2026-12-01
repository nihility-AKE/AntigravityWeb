from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

from fastapi import HTTPException, Request, WebSocket, status

from .config import AppConfig

COOKIE_NAME = "agyweb_session"
PBKDF2_ITERATIONS = 200_000
MAX_FAILED_ATTEMPTS = 5
ATTEMPT_WINDOW_SECONDS = 600
LOCKOUT_SECONDS = 900


def _chmod_owner_only(path: Path) -> None:
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


@dataclass
class RateLimitState:
    failures: List[float]
    locked_until: float = 0.0


class AuthManager:
    """PBKDF2-SHA256 password authentication + HMAC session manager + brute-force limiter."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._rate_limits: Dict[str, RateLimitState] = {}
        self._generated_password: str | None = None
        self._state = self._load_or_initialize()

    @property
    def generated_password(self) -> str | None:
        return self._generated_password

    def _hash_password(self, password: str, salt_hex: str) -> str:
        salt = bytes.fromhex(salt_hex)
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            PBKDF2_ITERATIONS,
        )
        return dk.hex()

    def _load_or_initialize(self) -> dict:
        if self.config.auth_path.is_file():
            try:
                data = json.loads(self.config.auth_path.read_text(encoding="utf-8"))
                if all(k in data for k in ("salt", "password_hash", "session_secret", "epoch")):
                    return data
            except (OSError, json.JSONDecodeError):
                pass

        env_pw = os.environ.get("AGYWEB_PASSWORD", "").strip()
        if env_pw and len(env_pw) >= 6:
            initial_pw = env_pw
        else:
            alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789"
            initial_pw = "".join(secrets.choice(alphabet) for _ in range(14))
            self._generated_password = initial_pw
            try:
                self.config.initial_password_file.write_text(initial_pw + "\n", encoding="utf-8")
                _chmod_owner_only(self.config.initial_password_file)
            except OSError:
                pass

        salt_hex = secrets.token_hex(16)
        state = {
            "salt": salt_hex,
            "password_hash": self._hash_password(initial_pw, salt_hex),
            "session_secret": secrets.token_hex(32),
            "epoch": 1,
            "updated_at": int(time.time()),
        }
        self._save_state(state)
        return state

    def _save_state(self, state: dict) -> None:
        self.config.auth_path.parent.mkdir(parents=True, exist_ok=True)
        self.config.auth_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        _chmod_owner_only(self.config.auth_path)
        self._state = state

    def reload(self) -> None:
        if self.config.auth_path.is_file():
            try:
                self._state = json.loads(self.config.auth_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass

    def set_password(self, new_password: str) -> None:
        if len(new_password) < 6:
            raise ValueError("密码长度至少需要 6 个字符")
        self.reload()
        salt_hex = secrets.token_hex(16)
        new_state = {
            "salt": salt_hex,
            "password_hash": self._hash_password(new_password, salt_hex),
            "session_secret": secrets.token_hex(32),
            "epoch": int(self._state.get("epoch", 1)) + 1,
            "updated_at": int(time.time()),
        }
        self._save_state(new_state)
        if self.config.initial_password_file.is_file():
            try:
                self.config.initial_password_file.unlink()
            except OSError:
                pass
        self._generated_password = None
        self._rate_limits.clear()

    def revoke_all_sessions(self) -> None:
        self.reload()
        self._state["session_secret"] = secrets.token_hex(32)
        self._state["epoch"] = int(self._state.get("epoch", 1)) + 1
        self._state["updated_at"] = int(time.time())
        self._save_state(self._state)

    def get_client_ip(self, client_host: str | None, headers: dict | object) -> str:
        host = client_host or "unknown"
        if host in ("127.0.0.1", "::1", "localhost"):
            getter = getattr(headers, "get", None)
            if callable(getter):
                cf_ip = getter("cf-connecting-ip")
                if cf_ip:
                    return cf_ip.strip()
                xff = getter("x-forwarded-for")
                if xff:
                    return xff.split(",")[0].strip()
        return host

    def check_rate_limit(self, ip: str) -> int:
        """Returns remaining lockout seconds (>0 if locked), else 0."""
        now = time.time()
        entry = self._rate_limits.get(ip)
        if not entry:
            return 0
        if entry.locked_until > now:
            return int(entry.locked_until - now) + 1
        entry.failures = [ts for ts in entry.failures if now - ts <= ATTEMPT_WINDOW_SECONDS]
        return 0

    def record_attempt(self, ip: str, success: bool) -> None:
        if success:
            self._rate_limits.pop(ip, None)
            return
        now = time.time()
        entry = self._rate_limits.setdefault(ip, RateLimitState(failures=[]))
        entry.failures = [ts for ts in entry.failures if now - ts <= ATTEMPT_WINDOW_SECONDS]
        entry.failures.append(now)
        if len(entry.failures) >= MAX_FAILED_EMPTS_SAFE():
            entry.locked_until = now + LOCKOUT_SECONDS

    def verify_password(self, password: str) -> bool:
        self.reload()
        expected = self._state.get("password_hash", "")
        salt_hex = self._state.get("salt", "")
        if not expected or not salt_hex:
            return False
        computed = self._hash_password(password, salt_hex)
        return hmac.compare_digest(computed, expected)

    def create_session_token(self) -> str:
        self.reload()
        now = int(time.time())
        payload = {
            "iat": now,
            "exp": now + self.config.session_days * 86400,
            "epoch": self._state["epoch"],
            "jti": secrets.token_hex(8),
        }
        payload_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        payload_b64 = _b64url_encode(payload_bytes)
        secret = bytes.fromhex(self._state["session_secret"])
        sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        return f"{payload_b64}.{_b64url_encode(sig)}"

    def verify_session_token(self, token: str | None) -> dict | None:
        if not token or "." not in token:
            return None
        self.reload()
        payload_b64, _, sig_b64 = token.partition(".")
        try:
            secret = bytes.fromhex(self._state["session_secret"])
            expected_sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
            actual_sig = _b64url_decode(sig_b64)
            if not hmac.compare_digest(expected_sig, actual_sig):
                return None
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except Exception:
            return None

        if payload.get("epoch") != self._state.get("epoch"):
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload

    def extract_request_token(self, request: Request) -> str | None:
        cookie_tok = request.cookies.get(COOKIE_NAME)
        if cookie_tok:
            return cookie_tok
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            return auth_header[7:].strip()
        return None

    def require_auth(self, request: Request) -> dict:
        token = self.extract_request_token(request)
        session = self.verify_session_token(token)
        if not session:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="未登录或会话已过期，请重新登录",
            )
        return session

    def verify_websocket(self, websocket: WebSocket) -> dict | None:
        token = websocket.cookies.get(COOKIE_NAME) or websocket.query_params.get("token")
        return self.verify_session_token(token)


def MAX_FAILED_EMPTS_SAFE() -> int:
    return MAX_FAILED_ATTEMPTS
