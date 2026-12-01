from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List

from .files_git import IGNORED_DIRS, compute_diff


def _parse_frontmatter(md_text: str) -> Dict[str, str]:
    meta: Dict[str, str] = {}
    if not md_text.startswith("---"):
        return meta
    end = md_text.find("\n---", 3)
    if end == -1:
        return meta
    block = md_text[3:end]
    for line in block.splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip().strip("'\"")
    return meta


def discover_customizations(project_path_str: str | None = None) -> Dict[str, List[Dict[str, Any]]]:
    """Discover installed Skills, Rules, Plugins, Custom Agents, and MCP Servers across ~/.gemini and workspace."""
    home_gemini = Path.home() / ".gemini"
    proj_root = Path(project_path_str).resolve() if project_path_str else None

    skills: List[Dict[str, Any]] = []
    rules: List[Dict[str, Any]] = []
    plugins: List[Dict[str, Any]] = []
    mcp_servers: List[Dict[str, Any]] = []
    agents: List[Dict[str, Any]] = []

    # 1. Skills discovery
    skill_roots: List[tuple[str, Path]] = [
        ("global", home_gemini / "skills"),
        ("global", home_gemini / "config" / "skills"),
        ("builtin", home_gemini / "antigravity" / "builtin" / "skills"),
    ]
    if proj_root:
        skill_roots.insert(0, ("workspace", proj_root / ".agents" / "skills"))
        skill_roots.insert(1, ("workspace", proj_root / ".gemini" / "skills"))

    seen_skills: set[str] = set()
    for scope, s_root in skill_roots:
        if not s_root.is_dir():
            continue
        for child in sorted(s_root.iterdir()):
            skill_md = child / "SKILL.md"
            if not skill_md.is_file():
                continue
            try:
                raw = skill_md.read_text(encoding="utf-8", errors="replace")
                fm = _parse_frontmatter(raw)
                name = fm.get("name") or child.name
                if f"{scope}:{name}" in seen_skills:
                    continue
                seen_skills.add(f"{scope}:{name}")
                skills.append(
                    {
                        "name": name,
                        "scope": scope,
                        "description": fm.get("description", "")[:220],
                        "path": str(skill_md),
                    }
                )
            except OSError:
                continue

    # 2. Rules discovery
    rule_candidates: List[tuple[str, Path]] = []
    if proj_root:
        for fname in ("AGENTS.md", "GEMINI.md", ".cursorrules"):
            f = proj_root / fname
            if f.is_file():
                rule_candidates.append(("workspace", f))
        for rdir in (proj_root / ".agents" / "rules", proj_root / ".gemini" / "rules"):
            if rdir.is_dir():
                for rf in sorted(rdir.glob("*.md")):
                    rule_candidates.append(("workspace", rf))

    for g_rdir in (home_gemini / "rules", home_gemini / "config" / "rules", home_gemini / "antigravity" / "rules"):
        if g_rdir.is_dir():
            for rf in sorted(g_rdir.glob("*.md")):
                rule_candidates.append(("global", rf))
    if (home_gemini / "GEMINI.md").is_file():
        rule_candidates.append(("global", home_gemini / "GEMINI.md"))

    for scope, rf in rule_candidates:
        try:
            txt = rf.read_text(encoding="utf-8", errors="replace")
            fm = _parse_frontmatter(txt)
            rules.append(
                {
                    "name": fm.get("name") or rf.stem,
                    "scope": scope,
                    "trigger": fm.get("trigger", "always"),
                    "preview": txt.strip().splitlines()[0][:140] if txt.strip() else "",
                    "content": txt[:8000],
                    "path": str(rf),
                }
            )
        except OSError:
            continue

    # 3. Plugins discovery
    plugin_roots: List[tuple[str, Path]] = [
        ("global", home_gemini / "config" / "plugins"),
        ("global", home_gemini / "antigravity" / "plugins"),
    ]
    if proj_root:
        plugin_roots.insert(0, ("workspace", proj_root / ".agents" / "plugins"))

    for scope, p_root in plugin_roots:
        if not p_root.is_dir():
            continue
        for child in sorted(p_root.iterdir()):
            if not child.is_dir():
                continue
            manifest = child / "plugin.json"
            meta_obj: Dict[str, Any] = {}
            if manifest.is_file():
                try:
                    meta_obj = json.loads(manifest.read_text(encoding="utf-8"))
                except Exception:
                    pass
            plugins.append(
                {
                    "name": meta_obj.get("name") or child.name,
                    "version": meta_obj.get("version", ""),
                    "description": meta_obj.get("description", ""),
                    "scope": scope,
                    "enabled": meta_obj.get("enabled", True),
                    "path": str(child),
                }
            )

    # 4. MCP Servers discovery
    mcp_files: List[tuple[str, Path]] = [
        ("global", home_gemini / "config" / "mcp_config.json"),
        ("global", home_gemini / "antigravity" / "mcp_config.json"),
    ]
    if proj_root:
        mcp_files.insert(0, ("workspace", proj_root / ".agents" / "mcp_config.json"))

    for scope, mf in mcp_files:
        if not mf.is_file():
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            servers = data.get("mcpServers") or data.get("servers") or {}
            if isinstance(servers, dict):
                for s_name, s_cfg in servers.items():
                    cmd = s_cfg.get("command", "") if isinstance(s_cfg, dict) else ""
                    url = s_cfg.get("url", "") if isinstance(s_cfg, dict) else ""
                    mcp_servers.append(
                        {
                            "name": s_name,
                            "scope": scope,
                            "transport": "http/sse" if url else "stdio",
                            "endpoint": url or cmd,
                        }
                    )
        except Exception:
            continue

    # 5. Custom Agents discovery
    agent_roots: List[tuple[str, Path]] = [
        ("global", home_gemini / "agents"),
        ("global", home_gemini / "config" / "agents"),
    ]
    if proj_root:
        agent_roots.insert(0, ("workspace", proj_root / ".agents" / "agents"))

    for scope, a_root in agent_roots:
        if not a_root.is_dir():
            continue
        for af in sorted(a_root.glob("*")):
            if af.suffix.lower() not in (".md", ".json", ".yaml", ".yml"):
                continue
            agents.append({"name": af.stem, "scope": scope, "path": str(af)})

    return {
        "plugins": plugins,
        "skills": skills,
        "rules": rules,
        "agents": agents,
        "mcp_servers": mcp_servers,
    }


def _fuzzy_score(query: str, candidate: str) -> int:
    """Subsequence & substring fuzzy scorer (higher is better, 0 means no match)."""
    if not query:
        return 1
    q = query.lower()
    c = candidate.lower()
    if q == c:
        return 200
    if c.endswith("/" + q) or Path(c).name == q:
        return 160
    if q in c:
        return 120 - min(40, c.index(q))
    # Subsequence match (e.g. 'bkmk' -> 'bookmarks.js')
    qi = 0
    gaps = 0
    for ch in c:
        if qi < len(q) and ch == q[qi]:
            qi += 1
        elif qi > 0:
            gaps += 1
    if qi == len(q):
        return max(10, 80 - gaps)
    return 0


def search_mentions(
    raw_query: str,
    project_path_str: str | None,
    conversations: List[Dict[str, Any]],
    artifacts: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Implement Antigravity 2.0 `@` Mention categorized fuzzy search."""
    q = (raw_query or "").strip()
    mode = "all"
    sub_q = q
    if q.lower().startswith("rules:"):
        mode = "rules"
        sub_q = q[6:].strip()
    elif q.lower().startswith("conversation:") or q.lower().startswith("conv:"):
        mode = "conversations"
        sub_q = q.split(":", 1)[1].strip()

    cust = discover_customizations(project_path_str)
    items: List[Dict[str, Any]] = []

    # Bare '@' suggests categories first + top recent files/conversations
    if q == "":
        items.append(
            {
                "category": "分类浏览",
                "kind": "category",
                "label": "规则 (Rules)",
                "sublabel": "引用工作区或全局规则 (@rules:)",
                "insert_query": "rules:",
            }
        )
        items.append(
            {
                "category": "分类浏览",
                "kind": "category",
                "label": "历史对话 (Conversation)",
                "sublabel": "引用历史对话上下文 (@conversation:)",
                "insert_query": "conversation:",
            }
        )

    # Files & Folders
    if mode == "all" and project_path_str and Path(project_path_str).is_dir():
        root = Path(project_path_str).resolve()
        file_hits: List[tuple[int, Dict[str, Any]]] = []
        count = 0
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".")]
            rel_dir = Path(dirpath).resolve().relative_to(root)
            if str(rel_dir) != ".":
                rel_posix = rel_dir.as_posix()
                sc = _fuzzy_score(sub_q, rel_posix)
                if sc > 0:
                    file_hits.append(
                        (
                            sc,
                            {
                                "category": "文件与目录",
                                "kind": "folder",
                                "label": rel_dir.name + "/",
                                "sublabel": rel_posix,
                                "value": str(Path(dirpath).resolve()),
                                "rel_path": rel_posix,
                            },
                        )
                    )
            for fn in filenames:
                if fn.startswith(".") and fn not in (".env.example", ".gitignore"):
                    continue
                count += 1
                if count > 1200:
                    break
                full_p = Path(dirpath) / fn
                rel_p = full_p.resolve().relative_to(root).as_posix()
                sc = _fuzzy_score(sub_q, rel_p)
                if sc > 0:
                    file_hits.append(
                        (
                            sc,
                            {
                                "category": "文件与目录",
                                "kind": "file",
                                "label": fn,
                                "sublabel": rel_p,
                                "value": str(full_p.resolve()),
                                "rel_path": rel_p,
                            },
                        )
                    )
            if count > 1200:
                break
        file_hits.sort(key=lambda x: (-x[0], x[1]["sublabel"]))
        items.extend(x[1] for x in file_hits[:12])

    # Rules
    if mode in ("all", "rules"):
        for r in cust["rules"]:
            sc = _fuzzy_score(sub_q, r["name"]) if sub_q else 50
            if sc > 0:
                items.append(
                    {
                        "category": "规则",
                        "kind": "rule",
                        "label": r["name"],
                        "sublabel": f"[{r['scope']}] {r['preview']}",
                        "value": r["content"],
                    }
                )

    # Past Conversations
    if mode in ("all", "conversations"):
        conv_hits = []
        for c in conversations[:40]:
            title = c.get("title", "")
            sc = _fuzzy_score(sub_q, title) if sub_q else (40 if q == "" else 0)
            if mode == "conversations" and not sub_q:
                sc = 50
            if sc > 0:
                conv_hits.append(
                    (
                        sc,
                        {
                            "category": "历史对话",
                            "kind": "conversation",
                            "label": title,
                            "sublabel": c.get("project_name", ""),
                            "value": c["id"],
                        },
                    )
                )
        conv_hits.sort(key=lambda x: -x[0])
        items.extend(x[1] for x in conv_hits[:8])

    # Artifacts
    if mode == "all" and sub_q:
        for a in artifacts[:20]:
            if _fuzzy_score(sub_q, a["title"]) > 0:
                items.append(
                    {
                        "category": "生成产物",
                        "kind": "artifact",
                        "label": a["title"],
                        "sublabel": a["kind"],
                        "value": a["content"][:4000],
                        "artifact_id": a["id"],
                    }
                )

    return {"items": items[:24]}


def summarize_workspace_review(project_path_str: str) -> Dict[str, Any]:
    """Compute per-file + total added/deleted line counts for the Overview 'Review' row & tab."""
    diff_info = compute_diff(project_path_str, rel_path="")
    raw_diff = diff_info.get("diff", "")
    files_map: Dict[str, Dict[str, Any]] = {}
    current_file: str | None = None
    total_add = 0
    total_del = 0

    for line in raw_diff.splitlines():
        if line.startswith("+++ b/"):
            fname = re.sub(r"\s+\(.*\)$", "", line[6:].strip())
            current_file = fname
            files_map.setdefault(fname, {"rel_path": fname, "added": 0, "deleted": 0})
        elif line.startswith("+") and not line.startswith("+++"):
            total_add += 1
            if current_file and current_file in files_map:
                files_map[current_file]["added"] += 1
        elif line.startswith("-") and not line.startswith("---"):
            total_del += 1
            if current_file and current_file in files_map:
                files_map[current_file]["deleted"] += 1

    return {
        "source": diff_info.get("source", "session-snapshot"),
        "total_added": total_add,
        "total_deleted": total_del,
        "files": list(files_map.values()),
        "diff": raw_diff,
    }
