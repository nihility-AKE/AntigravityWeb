from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from typing import Any, Dict, List

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .agent_engine import AgentEngine
from .auth import COOKIE_NAME, AuthManager
from .config import CONFIG
from .customizations import (
    discover_customizations,
    search_mentions,
    summarize_workspace_review,
)
from .database import Database
from .files_git import (
    compute_diff,
    create_entry,
    delete_entry,
    list_directory,
    read_text_file,
    resolve_safe_path,
    write_text_file,
)
from .oauth_wizard import OAuthWizardManager
from .local_bridge_server import LocalBridgeManager
from .terminal_ws import handle_terminal_websocket

STATIC_DIR = Path(__file__).resolve().parent / "static"

db = Database(CONFIG.db_path, CONFIG.projects_root)
auth = AuthManager(CONFIG)
bridge_mgr = LocalBridgeManager()
engine = AgentEngine(CONFIG, db, bridge=bridge_mgr)
oauth_wizard = OAuthWizardManager(CONFIG)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    sched_task = asyncio.create_task(engine.scheduler_loop())
    try:
        yield
    finally:
        sched_task.cancel()


app = FastAPI(
    title="AntigravityWeb",
    version=__version__,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


# ---- Request Schemas ----
class LoginRequest(BaseModel):
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class CreateProjectRequest(BaseModel):
    name: str
    path: str | None = None
    description: str = ""
    permission_mode: str = "inherit"


class UpdateProjectRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    default_model: str | None = None
    permission_mode: str | None = None
    sandbox_mode: str | None = None
    non_workspace_access: str | None = None


class CreateConversationRequest(BaseModel):
    project_id: str | None = None
    standalone: bool = False
    title: str = "New Conversation"
    model: str = ""
    effort: str = ""
    permission_mode: str = "inherit"


class UpdateConversationRequest(BaseModel):
    title: str | None = None
    pinned: int | None = None
    archived: int | None = None
    model: str | None = None
    effort: str | None = None
    permission_mode: str | None = None


class SaveFileRequest(BaseModel):
    project_id: str
    rel_path: str
    content: str


class CreateEntryRequest(BaseModel):
    project_id: str
    rel_path: str
    kind: str = "file"


class DiffRequest(BaseModel):
    project_id: str
    rel_path: str = ""
    proposed_content: str | None = None


class CreateArtifactRequest(BaseModel):
    project_id: str | None = None
    conversation_id: str | None = None
    title: str
    kind: str
    content: str
    language: str = ""


class ArtifactCommentRequest(BaseModel):
    quote: str = ""
    comment: str


class CreateScheduleRequest(BaseModel):
    project_id: str
    name: str
    prompt: str
    interval_minutes: int = 60
    model: str = ""
    permission_mode: str = "auto"


class ToggleScheduleRequest(BaseModel):
    enabled: bool


class CredentialsUpdateRequest(BaseModel):
    auth_mode: str = "oauth"
    gemini_api_key: str | None = None
    base_url: str | None = None


class OAuthSubmitRequest(BaseModel):
    code_or_url: str


# ---- Security Headers Middleware ----
@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response: Response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    if not request.url.path.startswith("/api/artifacts/"):
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return response


# ---- Public & Auth Endpoints ----
@app.get("/api/health")
async def health_check() -> Dict[str, Any]:
    return {"status": "ok", "version": __version__}


@app.get("/api/auth/status")
async def auth_status(request: Request) -> Dict[str, Any]:
    token = auth.extract_request_token(request)
    session = auth.verify_session_token(token)
    return {"authenticated": bool(session), "version": __version__}


@app.post("/api/auth/login")
async def login(payload: LoginRequest, request: Request, response: Response) -> Dict[str, Any]:
    ip = auth.get_client_ip(request.client.host if request.client else None, request.headers)
    lock_rem = auth.check_rate_limit(ip)
    if lock_rem > 0:
        raise HTTPException(status_code=429, detail=f"密码错误次数过多，请等待 {lock_rem} 秒后再试")

    if not auth.verify_password(payload.password):
        auth.record_attempt(ip, success=False)
        raise HTTPException(status_code=401, detail="登录密码错误")

    auth.record_attempt(ip, success=True)
    token = auth.create_session_token()
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=CONFIG.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return {"ok": True, "token": token}


@app.post("/api/auth/logout")
async def logout(response: Response) -> Dict[str, Any]:
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@app.post("/api/auth/password")
async def update_password(
    payload: ChangePasswordRequest,
    response: Response,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    if not auth.verify_password(payload.current_password):
        raise HTTPException(status_code=400, detail="当前密码验证失败")
    try:
        auth.set_password(payload.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    new_tok = auth.create_session_token()
    response.set_cookie(
        key=COOKIE_NAME,
        value=new_tok,
        max_age=CONFIG.session_days * 86400,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return {"ok": True, "message": "密码已更新，其他已登录设备已自动下线"}


# ---- System, Global Settings, Customizations & Mentions ----
@app.get("/api/system/status")
async def system_status(
    refresh_quota: bool = False,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    models, quota = await asyncio.gather(
        engine.list_models(),
        engine.get_quota_and_auth_status(force_refresh=refresh_quota),
    )
    return {
        "version": __version__,
        "runtime": engine.get_runtime_status(),
        "quota": quota,
        "bridge": bridge_mgr.get_status(),
        "models": models,
        "projects_root": str(CONFIG.projects_root),
        "standalone_project": db.get_standalone_project(),
        "settings": db.get_settings(),
    }


@app.get("/api/system/quota")
async def api_system_quota(
    refresh: bool = True,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    return await engine.get_quota_and_auth_status(force_refresh=refresh)


@app.post("/api/system/oauth/logout")
async def api_oauth_logout(_session: dict = Depends(auth.require_auth)) -> Dict[str, Any]:
    quota = await engine.logout_google_account()
    return {"ok": True, "quota": quota}


@app.patch("/api/settings")
async def api_update_settings(
    updates: Dict[str, Any],
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    saved = db.update_settings(updates)
    engine.sync_cli_settings()
    return {"settings": saved}


@app.post("/api/system/credentials")
async def update_credentials(
    payload: CredentialsUpdateRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    runtime = engine.save_credentials_config(
        auth_mode=payload.auth_mode,
        gemini_api_key=payload.gemini_api_key,
        base_url=payload.base_url,
    )
    return {"ok": True, "runtime": runtime}


@app.post("/api/system/oauth/start")
async def api_oauth_start(_session: dict = Depends(auth.require_auth)) -> Dict[str, Any]:
    engine.save_credentials_config(auth_mode="oauth")
    return await oauth_wizard.start()


@app.get("/api/system/oauth/status")
async def api_oauth_status(_session: dict = Depends(auth.require_auth)) -> Dict[str, Any]:
    return oauth_wizard.get_status()


@app.post("/api/system/oauth/submit")
async def api_oauth_submit(
    payload: OAuthSubmitRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    return await oauth_wizard.submit(payload.code_or_url)


@app.post("/api/system/oauth/cancel")
async def api_oauth_cancel(_session: dict = Depends(auth.require_auth)) -> Dict[str, Any]:
    return await oauth_wizard.cancel()


@app.get("/api/customizations")
async def api_customizations(
    project_id: str = "",
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    proj = db.get_project(project_id) if project_id else None
    return discover_customizations(proj["path"] if proj else None)


@app.get("/api/mentions/search")
async def api_mentions_search(
    q: str = "",
    project_id: str = "",
    conversation_id: str = "",
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    proj = db.get_project(project_id) if project_id else None
    convs = db.list_conversations()
    arts = db.list_artifacts(conversation_id=conversation_id) if conversation_id else db.list_artifacts(project_id=project_id or None)
    return search_mentions(q, proj["path"] if proj else None, convs, arts)


# ---- Projects & Project Settings ----
@app.get("/api/projects")
async def api_list_projects(_session: dict = Depends(auth.require_auth)) -> Dict[str, Any]:
    return {
        "projects": db.list_projects(include_standalone=False),
        "standalone": db.get_standalone_project(),
    }


@app.post("/api/projects")
async def api_create_project(
    payload: CreateProjectRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    try:
        proj = db.create_project(
            name=payload.name,
            path_str=payload.path,
            description=payload.description,
            permission_mode=payload.permission_mode,
        )
        return {"project": proj}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.patch("/api/projects/{project_id}")
async def api_update_project(
    project_id: str,
    payload: UpdateProjectRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    updated = db.update_project(
        project_id,
        name=payload.name,
        description=payload.description,
        default_model=payload.default_model,
        permission_mode=payload.permission_mode,
        sandbox_mode=payload.sandbox_mode,
        non_workspace_access=payload.non_workspace_access,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="项目不存在")
    return {"project": updated}


@app.delete("/api/projects/{project_id}")
async def api_delete_project(
    project_id: str,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    try:
        db.delete_project(project_id)
        return {"ok": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---- Conversations & Messages ----
@app.get("/api/conversations")
async def api_list_conversations(
    project_id: str | None = None,
    q: str | None = None,
    include_archived: bool = False,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    return {
        "conversations": db.list_conversations(
            project_id=project_id,
            query=q,
            include_archived=include_archived,
        )
    }


@app.post("/api/conversations")
async def api_create_conversation(
    payload: CreateConversationRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    try:
        conv = db.create_conversation(
            project_id=payload.project_id,
            standalone=payload.standalone,
            title=payload.title,
            model=payload.model,
            effort=payload.effort,
            permission_mode=payload.permission_mode,
        )
        return {"conversation": conv}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/conversations/{conversation_id}")
async def api_get_conversation(
    conversation_id: str,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    conv = db.get_conversation(conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    return {
        "conversation": conv,
        "messages": db.list_messages(conversation_id),
        "artifacts": db.list_artifacts(conversation_id=conversation_id),
    }


@app.patch("/api/conversations/{conversation_id}")
async def api_update_conversation(
    conversation_id: str,
    payload: UpdateConversationRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    conv = db.update_conversation(
        conversation_id,
        title=payload.title,
        pinned=payload.pinned,
        archived=payload.archived,
        model=payload.model,
        effort=payload.effort,
        permission_mode=payload.permission_mode,
    )
    if not conv:
        raise HTTPException(status_code=404, detail="对话不存在")
    return {"conversation": conv}


@app.delete("/api/conversations/{conversation_id}")
async def api_delete_conversation(
    conversation_id: str,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    await engine.abort_conversation(conversation_id)
    db.delete_conversation(conversation_id)
    return {"ok": True}


@app.post("/api/conversations/{conversation_id}/abort")
async def api_abort_conversation(
    conversation_id: str,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    stopped = await engine.abort_conversation(conversation_id)
    return {"ok": True, "stopped": stopped}


# ---- Streaming Chat WebSocket ----
@app.websocket("/ws/chat")
async def ws_chat(websocket: WebSocket) -> None:
    session = auth.verify_websocket(websocket)
    if not session:
        await websocket.close(code=4401)
        return

    await websocket.accept()
    try:
        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            action = data.get("action", "send")
            conv_id = data.get("conversation_id", "")

            if action == "abort":
                await engine.abort_conversation(conv_id)
                await websocket.send_json({"type": "aborted", "conversation_id": conv_id})
                continue

            if action == "send":
                prompt = (data.get("prompt") or "").strip()
                if not prompt or not conv_id:
                    await websocket.send_json({"type": "error", "error": "缺少会话或消息内容"})
                    continue
                chips = data.get("chips") or []
                model = data.get("model", "")
                effort = data.get("effort", "")
                perm_mode = data.get("permission_mode", "inherit")

                async for ev in engine.stream_turn(
                    conversation_id=conv_id,
                    prompt=prompt,
                    chips=chips,
                    model=model,
                    effort=effort,
                    permission_mode=perm_mode,
                ):
                    await websocket.send_json(ev)
    except WebSocketDisconnect:
        pass


# ---- Workspace Files, Git Diff & Review Summary ----
def _require_project_path(project_id: str) -> str:
    proj = db.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    return proj["path"]


@app.get("/api/review")
async def api_workspace_review(
    project_id: str,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    root = _require_project_path(project_id)
    return summarize_workspace_review(root)


@app.get("/api/files/tree")
async def api_files_tree(
    project_id: str,
    rel_path: str = "",
    show_hidden: bool = False,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    root = _require_project_path(project_id)
    return list_directory(root, rel_path=rel_path, show_hidden=show_hidden)


@app.get("/api/files/read")
async def api_files_read(
    project_id: str,
    rel_path: str,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    root = _require_project_path(project_id)
    return read_text_file(root, rel_path=rel_path)


@app.post("/api/files/write")
async def api_files_write(
    payload: SaveFileRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    root = _require_project_path(payload.project_id)
    return write_text_file(root, rel_path=payload.rel_path, content=payload.content)


@app.post("/api/files/create")
async def api_files_create(
    payload: CreateEntryRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    root = _require_project_path(payload.project_id)
    return create_entry(root, rel_path=payload.rel_path, kind=payload.kind)


@app.delete("/api/files/delete")
async def api_files_delete(
    project_id: str,
    rel_path: str,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    root = _require_project_path(project_id)
    return delete_entry(root, rel_path=rel_path)


@app.post("/api/files/upload")
async def api_files_upload(
    project_id: str = Form(...),
    rel_dir: str = Form(""),
    conversation_id: str = Form(""),
    files: List[UploadFile] = File(...),
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    root = _require_project_path(project_id)
    dest_dir = resolve_safe_path(root, rel_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    saved: List[Dict[str, str]] = []
    names_only: List[str] = []
    for f in files:
        safe_name = Path(f.filename or "upload.bin").name
        rel_out = f"{rel_dir}/{safe_name}" if rel_dir else safe_name
        out_path = resolve_safe_path(root, rel_out)
        data = await f.read()
        out_path.write_bytes(data)
        saved.append({"name": safe_name, "rel_path": rel_out, "full_path": str(out_path)})
        names_only.append(safe_name)

    if conversation_id and names_only:
        db.record_conversation_uploads(conversation_id, names_only)
    return {"ok": True, "uploaded": names_only, "items": saved}


@app.get("/api/files/download")
async def api_files_download(
    project_id: str,
    rel_path: str,
    _session: dict = Depends(auth.require_auth),
) -> FileResponse:
    root = _require_project_path(project_id)
    target = resolve_safe_path(root, rel_path)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(path=str(target), filename=target.name)


@app.post("/api/files/diff")
async def api_files_diff(
    payload: DiffRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    root = _require_project_path(payload.project_id)
    return compute_diff(root, rel_path=payload.rel_path, proposed_content=payload.proposed_content)


# ---- Artifacts & Review Comments ----
@app.get("/api/artifacts")
async def api_list_artifacts(
    project_id: str | None = None,
    conversation_id: str | None = None,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    return {"artifacts": db.list_artifacts(project_id=project_id, conversation_id=conversation_id)}


@app.post("/api/artifacts")
async def api_create_artifact(
    payload: CreateArtifactRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    art = db.create_artifact(
        title=payload.title,
        kind=payload.kind,
        content=payload.content,
        conversation_id=payload.conversation_id,
        project_id=payload.project_id,
        language=payload.language,
    )
    return {"artifact": art}


@app.post("/api/artifacts/{artifact_id}/comments")
async def api_comment_artifact(
    artifact_id: str,
    payload: ArtifactCommentRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    updated = db.add_artifact_comment(artifact_id, payload.quote, payload.comment)
    if not updated:
        raise HTTPException(status_code=404, detail="Artifact 不存在")
    return {"artifact": updated}


@app.delete("/api/artifacts/{artifact_id}")
async def api_delete_artifact(
    artifact_id: str,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    db.delete_artifact(artifact_id)
    return {"ok": True}


@app.get("/api/artifacts/{artifact_id}/raw")
async def api_artifact_raw_sandbox(
    artifact_id: str,
    _session: dict = Depends(auth.require_auth),
) -> Response:
    items = db.list_artifacts()
    target = next((a for a in items if a["id"] == artifact_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Artifact 不存在")
    headers = {
        "Content-Security-Policy": "sandbox allow-scripts; default-src 'unsafe-inline' 'unsafe-eval' data: blob: https:;",
    }
    media = "image/svg+xml" if target["kind"] == "svg" else "text/html; charset=utf-8"
    return Response(content=target["content"], media_type=media, headers=headers)


# ---- Scheduled Tasks ----
@app.get("/api/schedules")
async def api_list_schedules(_session: dict = Depends(auth.require_auth)) -> Dict[str, Any]:
    return {"schedules": db.list_schedules()}


@app.post("/api/schedules")
async def api_create_schedule(
    payload: CreateScheduleRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    sched = db.create_schedule(
        project_id=payload.project_id,
        name=payload.name,
        prompt=payload.prompt,
        interval_minutes=payload.interval_minutes,
        model=payload.model,
        permission_mode=payload.permission_mode,
    )
    return {"schedule": sched}


@app.patch("/api/schedules/{schedule_id}")
async def api_toggle_schedule(
    schedule_id: str,
    payload: ToggleScheduleRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    updated = db.toggle_schedule(schedule_id, payload.enabled)
    if not updated:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    return {"schedule": updated}


@app.post("/api/schedules/{schedule_id}/run")
async def api_run_schedule_now(
    schedule_id: str,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    items = db.list_schedules()
    target = next((s for s in items if s["id"] == schedule_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    conv = await engine.trigger_schedule_now(target)
    return {"ok": True, "conversation": conv}


@app.delete("/api/schedules/{schedule_id}")
async def api_delete_schedule(
    schedule_id: str,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    db.delete_schedule(schedule_id)
    return {"ok": True}


# ---- Local PC Bridge (Reverse WebSocket RPC + MCP Loopback + Desktop Sync) ----
class BridgeRpcRequest(BaseModel):
    method: str
    params: Dict[str, Any] = {}


class DesktopSyncPayload(BaseModel):
    device_name: str = "Windows-PC"
    conversations: List[Dict[str, Any]] = []


@app.websocket("/ws/local-bridge")
async def ws_local_bridge(websocket: WebSocket) -> None:
    session = auth.verify_websocket(websocket)
    if not session:
        await websocket.close(code=4401)
        return
    await bridge_mgr.handle_websocket(websocket)


@app.get("/api/bridge/status")
async def api_bridge_status(_session: dict = Depends(auth.require_auth)) -> Dict[str, Any]:
    return bridge_mgr.get_status()


@app.post("/api/bridge/rpc")
async def api_bridge_rpc(
    payload: BridgeRpcRequest,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    result = await bridge_mgr.call_pc(payload.method, payload.params)
    return {"ok": True, "result": result}


@app.post("/api/internal/bridge-rpc")
async def api_internal_bridge_rpc(payload: BridgeRpcRequest, request: Request) -> Dict[str, Any]:
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(status_code=403, detail="Loopback only")
    if request.headers.get("x-bridge-secret") != bridge_mgr.internal_secret:
        raise HTTPException(status_code=403, detail="Invalid bridge secret")

    if payload.method == "pc_status":
        return {"ok": True, "result": bridge_mgr.get_status()}
    res = await bridge_mgr.call_pc(payload.method, payload.params)
    return {"ok": True, "result": res}


@app.post("/api/sync/desktop-conversations")
async def api_sync_desktop_conversations(
    payload: DesktopSyncPayload,
    _session: dict = Depends(auth.require_auth),
) -> Dict[str, Any]:
    stats = db.upsert_desktop_conversations(payload.device_name, payload.conversations)
    return {"ok": True, **stats}


# ---- WebSocket Interactive Terminal ----
@app.websocket("/ws/terminal")
async def ws_terminal(websocket: WebSocket, project_id: str = "") -> None:
    session = auth.verify_websocket(websocket)
    if not session:
        await websocket.close(code=4401)
        return

    proj = db.get_project(project_id) if project_id else None
    if not proj:
        projs = db.list_projects()
        proj = projs[0] if projs else db.get_standalone_project()
    cwd = proj["path"] if proj else str(CONFIG.projects_root)

    await websocket.accept()
    await handle_terminal_websocket(websocket, cwd)


# ---- Static Frontend & SPA Entrypoint ----
if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/manifest.json")
async def pwa_manifest() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "manifest.json"), media_type="application/manifest+json")


@app.get("/", response_class=HTMLResponse)
async def index_page() -> Response:
    index_file = STATIC_DIR / "index.html"
    if not index_file.is_file():
        return JSONResponse({"error": "Frontend assets missing"}, status_code=500)
    return HTMLResponse(index_file.read_text(encoding="utf-8"))
