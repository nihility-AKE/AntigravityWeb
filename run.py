#!/usr/bin/env python3
"""Cross-platform launcher and password utility for AntigravityWeb."""

from __future__ import annotations

import argparse
import os
import sys

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="AntigravityWeb Server & Management Utility")
    parser.add_argument("--host", default=os.environ.get("AGYWEB_HOST", "127.0.0.1"), help="Bind host")
    parser.add_argument("--port", type=int, default=int(os.environ.get("AGYWEB_PORT", "3001")), help="Bind port")
    parser.add_argument("--set-password", metavar="NEW_PASSWORD", help="Reset the web login password and exit")
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload for development")
    args = parser.parse_args()

    os.environ["AGYWEB_HOST"] = args.host
    os.environ["AGYWEB_PORT"] = str(args.port)

    from app.auth import AuthManager
    from app.config import AppConfig

    cfg = AppConfig.from_env()
    auth_mgr = AuthManager(cfg)

    if args.set_password:
        try:
            auth_mgr.set_password(args.set_password)
        except ValueError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            sys.exit(1)
        print("[OK] AntigravityWeb 登录密码已更新，所有旧设备会话已注销。")
        return

    print("=" * 62)
    print("  🪐 AntigravityWeb — Self-Hosted Google Antigravity Workbench")
    print("=" * 62)
    print(f"  监听地址 : http://{cfg.host}:{cfg.port}")
    print(f"  数据目录 : {cfg.data_dir}")
    print(f"  项目目录 : {cfg.projects_root}")
    if auth_mgr.generated_password:
        print("-" * 62)
        print(f"  🔐 首次启动自动生成的登录密码 : {auth_mgr.generated_password}")
        print(f"     (已同步保存至 {cfg.initial_password_file})")
    elif cfg.initial_password_file.is_file():
        saved_pw = cfg.initial_password_file.read_text(encoding="utf-8").strip()
        print("-" * 62)
        print(f"  🔐 当前初始登录密码 : {saved_pw}")
    print("=" * 62)

    uvicorn.run(
        "app.main:app",
        host=cfg.host,
        port=cfg.port,
        reload=args.reload,
        log_level="info",
    )


if __name__ == "__main__":
    main()
