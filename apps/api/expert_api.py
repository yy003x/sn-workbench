from __future__ import annotations

import asyncio
import ipaddress
import json
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from apps.api import expert_agent as agent
from apps.api import expert_acp_session as acp_session
from apps.api.expert_acp_state import current_run, file_page, permission_page
from apps.api import expert_models as models
from apps.api import expert_commands, expert_projects, projects
from apps.api import expert_tasks as tasks
from apps.api.expert_drafts import designer_op, session_op
from apps.api.expert_files import get_file, image_type, publish_file
from apps.api.expert_store import ExpertError, active_project, api_path, base_state_root, fields, get, records, runtime_mode, skills, state_root, transaction
from apps.api.expert_workspaces import workspace_archive


router = APIRouter(tags=["专家工作台"])
BODY = {"requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object"}}}}}


async def project_context(project_id: str):
    if project_id not in projects.web_projects():
        raise ExpertError("未登记的项目", 404)
    token = active_project.set(project_id)
    try:
        yield
    finally:
        active_project.reset(token)


@asynccontextmanager
async def lifespan(app):
    expert_projects.check_migration()
    if runtime_mode() == "read-only":
        yield
        return
    if (state_root() / "workbench.sqlite3").exists():
        with transaction(write=True) as db:
            models.migrate_key(db)
        agent.recover()
    for folder in (base_state_root() / "projects").glob("*/workbench.sqlite3"):
        if folder.is_symlink() or folder.parent.is_symlink() or folder.parent.name not in projects.web_projects():
            continue
        token = active_project.set(folder.parent.name)
        try:
            agent.recover()
        finally:
            active_project.reset(token)
    yield
    jobs = list(agent.active.values())
    for job in jobs:
        job.cancel()
    await asyncio.gather(*jobs, return_exceptions=True)


def loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def origin(request):
    url = request.url
    if not request.client or not loopback(request.client.host) or not loopback(url.hostname):
        raise ExpertError("专家控制接口仅接受本机连接", 403)
    scheme = {"ws": "http", "wss": "https"}.get(url.scheme, url.scheme)
    base = f"{scheme}://{url.netloc}"
    observed = request.headers.get("origin")
    if observed and observed != base:
        raise ExpertError("浏览器请求来源与工作台不一致", 403)
    if request.headers.get("sec-fetch-site") == "cross-site" and getattr(request, "method", None) != "GET":
        raise ExpertError("拒绝跨站控制请求", 403)
    return base


@router.get("/acp")
async def acp_options(request: Request):
    origin(request)
    with transaction() as db:
        return acp_session.options(db)


@router.get("/acp/sessions/{session_id}")
async def acp_status(session_id: str, request: Request):
    origin(request)
    with transaction() as db:
        return acp_session.session_view(db, session_id)


@router.get("/acp/sessions/{session_id}/files")
async def acp_files(session_id: str, run_id: str, request: Request, offset: int = 0):
    origin(request)
    with transaction() as db:
        return file_page(current_run(db, session_id, run_id), offset)


@router.get("/acp/sessions/{session_id}/permissions")
async def acp_permissions(session_id: str, request: Request, before: int | None = None, request_id: str | None = None):
    origin(request)
    with transaction() as db:
        return permission_page(db, session_id, before, request_id)


@router.websocket("/acp")
async def acp_socket(socket: WebSocket):
    try:
        origin(socket)
    except ExpertError:
        await socket.close(code=1008)
        return
    await acp_session.serve(socket)


def error(exc):
    outcome = "unknown" if exc.code == "EXECUTION_INDETERMINATE" else "rejected"
    return JSONResponse({"error": {"code": exc.code, "message": str(exc), "outcome": outcome}}, status_code=exc.status)


async def payload(request):
    origin(request)
    if request.query_params or request.headers.get("content-type", "").partition(";")[0].lower() != "application/json":
        raise ExpertError("请以 POST JSON 发送请求")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 2 * 1024 * 1024:
            raise ExpertError("请求正文过大", 413)
        body.extend(chunk)
    try:
        value = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise ExpertError("JSON 正文无效") from exc
    if not isinstance(value, dict):
        raise ExpertError("请求正文须为对象")
    return value


def public_results(value, base):
    for row in value.get("results", []):
        if not isinstance(row, dict):
            continue
        for file in row.get("artifacts", []):
            if file.get("fileId"):
                file["url"] = base + api_path("expert-files/" + file["fileId"])
    return value


@router.post("/agent/{operation}", openapi_extra=BODY)
async def expert_session(operation: str, request: Request):
    args = await payload(request)
    action = None
    reading = operation in ("info", "sessions", "session") or (operation == "send" and runtime_mode() == "read-only")
    with transaction(write=not reading) as db:
        if operation in ("info", "settings"):
            if operation == "info":
                fields(args, set())
            result = agent.info(db, args if operation == "settings" else None)
        elif operation in ("send", "permit", "answer", "cancel"):
            result, action = agent.command(db, operation, args)
        else:
            if args.get("workspace") is not None:
                get(db, "release", args["workspace"])
                if args.get("taskId"):
                    tasks.task_for(db, args["workspace"], args["taskId"])
            result = session_op(db, operation, args)
    agent.schedule(action)
    return result


@router.post("/designer/{operation}", openapi_extra=BODY)
async def expert_designer(operation: str, request: Request):
    args = await payload(request)
    if operation in ("settings", "models"):
        with transaction(write=bool(args), root=base_state_root()) as shared:
            return models.configure(shared, operation, args)
    with transaction(write=operation not in ("info", "drafts", "draft-load", "load", "publication")) as db:
        if operation == "info":
            fields(args, set())
            return {**models.public(models.connection(db)), "skills": list(skills()), "releases": [
                r["id"] for r in records(db, "release") if r.get("kind") != "workspace"]}
        if operation == "publish":
            fields(args, {"id", "revision"})
            return session_op(db, "publish", args)
        if operation == "run":
            fields(args, {"release", "input"})
            receipt = tasks.workspace_op(db, args.get("release"), "start", {"input": args.get("input")}, auto_enable=True)
            return {"release": args["release"], "status": 201, "receipt": receipt}
        if operation == "prepare":
            return tasks.prepare(db, args)
        if operation in ("confirm", "dismiss"):
            return tasks.confirm(db, args, dismiss=operation == "dismiss")
        if operation == "publication":
            fields(args, {"id"})
            return get(db, "publication", args.get("id"))
        return designer_op(db, operation, args)


@router.post("/services", openapi_extra=BODY)
async def expert_services(request: Request):
    fields(await payload(request), set())
    with transaction() as db:
        return {"services": tasks.services(db)}


@router.post("/catalog", openapi_extra=BODY)
async def expert_catalog(request: Request):
    fields(await payload(request), set())
    return tasks.catalog()


@router.post("/studio/{operation}", openapi_extra=BODY)
async def studio(operation: str, request: Request):
    args = await payload(request)
    if operation == "projects":
        fields(args, set())
        return {"items": [{"id": p.id, "title": "司南工作区" if p.id == "global" else p.title}
                          for p in projects.web_projects().values()]}
    if operation == "assets":
        return await asyncio.to_thread(expert_projects.read_assets, args)
    with transaction() as db:
        if operation == "preview":
            return expert_projects.preview(db, args)
        if operation == "tasks":
            return expert_projects.task_index(db, args)
    raise ExpertError("未知工作台操作", 404)


@router.post("/services/{workspace}/{operation}", openapi_extra=BODY)
async def expert_service(workspace: str, operation: str, request: Request):
    fields(await payload(request), set())
    with transaction(write=operation not in ("status", "logs")) as db:
        return tasks.manage(db, workspace, operation)


@router.post("/task-panel/{workspace}/{operation}", openapi_extra=BODY)
@router.post("/workspaces/{workspace}/{operation}", openapi_extra=BODY)
async def expert_workspace(workspace: str, operation: str, request: Request):
    args = await payload(request)
    if runtime_mode() == "read-only" and operation not in tasks.READ:
        raise ExpertError("旧工作台处于只读模式", 409, "READ_ONLY")
    if request.url.path.split("/")[-3] == "task-panel" and operation not in tasks.READ:
        raise ExpertError("任务面板控制操作需要确认卡", 403)
    if operation == "repair":
        result = await tasks.repair_workspace(workspace, args)
        return JSONResponse(result, status_code=202 if result.get("resumed") else 200)
    if operation == "invoke":
        with transaction() as db:
            release = get(db, "release", workspace)
            if not tasks.service(db, release)["running"]:
                raise ExpertError("Workspace 已暂停受理", 409)
        return await asyncio.to_thread(expert_commands.invoke, release, args)
    with transaction(write=operation not in tasks.READ) as db:
        value = tasks.workspace_op(db, workspace, operation, args)
    status = 200 if operation in tasks.READ else 201 if operation in ("start", "action") else 202
    return JSONResponse(public_results(value, origin(request)), status_code=status)


@router.post("/publish", openapi_extra=BODY)
async def expert_publish(request: Request):
    args = fields(await payload(request), {"path"})
    try:
        with transaction(write=True) as db:
            return publish_file(db, args.get("path"), origin(request))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ExpertError("发布文件或附件无法读取") from exc


@router.get("/expert-files/{key}")
async def expert_file(key: str, request: Request, image: bool = False):
    origin(request)
    with transaction() as db:
        name, data = get_file(db, key)
    mime = image_type(data) if image else None
    if image and not mime:
        raise ExpertError("不是支持的内嵌图片", 400)
    headers = {"Content-Disposition": ("inline" if mime else "attachment") + "; filename*=UTF-8''" + quote(name, safe=""),
               "Content-Security-Policy": "default-src 'none'; sandbox", "X-Content-Type-Options": "nosniff",
               "Cache-Control": "private, max-age=31536000, immutable"}
    return Response(data, media_type=mime or "application/octet-stream", headers=headers)


@router.get("/studio-files/{group}/{ref:path}")
async def studio_file(group: str, ref: str, request: Request):
    origin(request)
    with ExitStack() as stack:
        try:
            stream, size = stack.enter_context(expert_projects.source_file(group, ref))
        except OSError as exc:
            raise ExpertError("项目文件不可读取", 404) from exc
        owner = stack.pop_all()
    def chunks():
        with owner:
            yield from iter(lambda: stream.read(65536), b"")
    return StreamingResponse(chunks(), media_type="application/octet-stream", background=BackgroundTask(owner.close),
        headers={"Content-Length": str(size), "Content-Disposition": "attachment; filename*=UTF-8''" + quote(Path(ref).name, safe=""),
                 "Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; sandbox", "X-Content-Type-Options": "nosniff"})


@router.get("/expert-releases/{release}/workspace.zip")
async def expert_export(release: str, request: Request):
    origin(request)
    with transaction() as db:
        item = get(db, "release", release)
        if item.get("kind") == "workspace":
            raise ExpertError("仅已发布设计可导出", 400)
        data = workspace_archive(item)
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{release}.zip"'})
