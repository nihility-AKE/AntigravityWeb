from __future__ import annotations

import difflib
import mimetypes
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List

from fastapi import HTTPException, status

IGNORED_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
MAX_TEXT_BYTES = 2 * 1024 * 1024  # 2 MiB

# Keep initial file snapshots per path so Unified Diff works even without Git installed
_FILE_BASELINES: Dict[str, str] = {}


def resolve_safe_path(project_root_str: str, rel_path: str = "") -> Path:
    root = Path(project_root_str).resolve()
    root.mkdir(parents=True, exist_ok=True)
    cleaned = (rel_path or "").strip().lstrip("/\\")
    target = (root / cleaned).resolve() if cleaned else root
    try:
        target.relative_to(root)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="禁止访问项目工作区以外的路径",
        )
    return target


def list_directory(project_root_str: str, rel_path: str = "", show_hidden: bool = False) -> Dict[str, Any]:
    root = Path(project_root_str).resolve()
    target = resolve_safe_path(project_root_str, rel_path)
    if not target.exists():
        raise HTTPException(status_code=404, detail="目录不存在")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail="目标路径不是目录")

    entries: List[Dict[str, Any]] = []
    for child in target.iterdir():
        name = child.name
        if not show_hidden and name in IGNORED_DIRS:
            continue
        if not show_hidden and name.startswith(".") and name not in (".env.example", ".gitignore"):
            continue
        try:
            st = child.stat()
            is_dir = child.is_dir()
            entries.append(
                {
                    "name": name,
                    "rel_path": child.resolve().relative_to(root).as_posix(),
                    "type": "dir" if is_dir else "file",
                    "size": 0 if is_dir else st.st_size,
                    "mtime": int(st.st_mtime),
                    "ext": "" if is_dir else child.suffix.lower().lstrip("."),
                }
            )
        except OSError:
            continue

    entries.sort(key=lambda item: (0 if item["type"] == "dir" else 1, item["name"].lower()))
    current_rel = "" if target == root else target.relative_to(root).as_posix()
    parent_rel = "" if target == root else ("" if target.parent == root else target.parent.relative_to(root).as_posix())
    return {
        "current_path": current_rel,
        "parent_path": parent_rel if target != root else None,
        "entries": entries,
    }


def read_text_file(project_root_str: str, rel_path: str) -> Dict[str, Any]:
    target = resolve_safe_path(project_root_str, rel_path)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    size = target.stat().st_size
    if size > MAX_TEXT_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 2MB 在线编辑限制，请直接下载查看")

    raw = target.read_bytes()
    if b"\x00" in raw[:8192]:
        mime, _ = mimetypes.guess_type(target.name)
        return {
            "rel_path": rel_path,
            "name": target.name,
            "binary": True,
            "mime": mime or "application/octet-stream",
            "size": size,
            "content": "",
        }

    text = raw.decode("utf-8", errors="replace")
    key = str(target)
    if key not in _FILE_BASELINES:
        _FILE_BASELINES[key] = text

    return {
        "rel_path": Path(rel_path).as_posix(),
        "name": target.name,
        "binary": False,
        "size": size,
        "ext": target.suffix.lower().lstrip("."),
        "content": text,
    }


def write_text_file(project_root_str: str, rel_path: str, content: str) -> Dict[str, Any]:
    target = resolve_safe_path(project_root_str, rel_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    key = str(target)
    if target.is_file() and key not in _FILE_BASELINES:
        try:
            _FILE_BASELINES[key] = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            _FILE_BASELINES[key] = ""
    elif not target.exists() and key not in _FILE_BASELINES:
        _FILE_BASELINES[key] = ""

    target.write_text(content, encoding="utf-8", newline="\n")
    return {
        "ok": True,
        "rel_path": Path(rel_path).as_posix(),
        "size": target.stat().st_size,
    }


def create_entry(project_root_str: str, rel_path: str, kind: str = "file") -> Dict[str, Any]:
    target = resolve_safe_path(project_root_str, rel_path)
    if target.exists():
        raise HTTPException(status_code=409, detail="同名文件或目录已存在")
    if kind == "dir":
        target.mkdir(parents=True, exist_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
        _FILE_BASELINES[str(target)] = ""
    return {"ok": True, "rel_path": Path(rel_path).as_posix(), "type": kind}


def delete_entry(project_root_str: str, rel_path: str) -> Dict[str, Any]:
    root = Path(project_root_str).resolve()
    target = resolve_safe_path(project_root_str, rel_path)
    if target == root:
        raise HTTPException(status_code=400, detail="不能删除项目根目录")
    if not target.exists():
        raise HTTPException(status_code=404, detail="目标不存在")
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    return {"ok": True}


def compute_diff(
    project_root_str: str,
    rel_path: str = "",
    proposed_content: str | None = None,
) -> Dict[str, Any]:
    """Compute unified diff via Git (if available) or Python difflib against baseline/disk."""
    root = Path(project_root_str).resolve()
    git_bin = shutil.which("git")

    # Case 1: Unsaved editor buffer vs current disk content
    if rel_path and proposed_content is not None:
        target = resolve_safe_path(project_root_str, rel_path)
        disk_text = ""
        if target.is_file():
            disk_text = target.read_text(encoding="utf-8", errors="replace")
        diff_lines = list(
            difflib.unified_diff(
                disk_text.splitlines(keepends=True),
                proposed_content.splitlines(keepends=True),
                fromfile=f"a/{rel_path} (磁盘文件)",
                tofile=f"b/{rel_path} (编辑器修改)",
            )
        )
        return {"source": "editor-buffer", "diff": "".join(diff_lines)}

    # Case 2: Try Git diff if inside a Git repo
    if git_bin and (root / ".git").exists():
        try:
            cmd = [git_bin, "diff", "HEAD"]
            if rel_path:
                resolve_safe_path(project_root_str, rel_path)
                cmd.extend(["--", rel_path])
            res = subprocess.run(
                cmd,
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
            status_res = subprocess.run(
                [git_bin, "status", "--short"],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
            if res.returncode == 0 and (res.stdout.strip() or status_res.stdout.strip()):
                return {
                    "source": "git",
                    "status": status_res.stdout.strip(),
                    "diff": res.stdout,
                }
        except Exception:
            pass

    # Case 3: Compare saved file against initial session baseline
    if rel_path:
        target = resolve_safe_path(project_root_str, rel_path)
        current_text = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
        baseline_text = _FILE_BASELINES.get(str(target), current_text)
        diff_lines = list(
            difflib.unified_diff(
                baseline_text.splitlines(keepends=True),
                current_text.splitlines(keepends=True),
                fromfile=f"a/{rel_path} (初始版本)",
                tofile=f"b/{rel_path} (当前已保存)",
            )
        )
        return {"source": "session-snapshot", "diff": "".join(diff_lines)}

    # Workspace-wide snapshot diff summary
    chunks: List[str] = []
    for path_key, base_txt in list(_FILE_BASELINES.items()):
        p = Path(path_key)
        try:
            rel = p.resolve().relative_to(root).as_posix()
        except ValueError:
            continue
        cur_txt = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        if cur_txt != base_txt:
            chunks.extend(
                difflib.unified_diff(
                    base_txt.splitlines(keepends=True),
                    cur_txt.splitlines(keepends=True),
                    fromfile=f"a/{rel}",
                    tofile=f"b/{rel}",
                )
            )
    return {"source": "session-snapshot", "diff": "".join(chunks)}
