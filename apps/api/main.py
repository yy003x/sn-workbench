#!/usr/bin/env python3
"""FastAPI entrypoint for the personal Agent workbench."""
from __future__ import annotations

from http import HTTPStatus
from pathlib import Path
import json
import re
import subprocess
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from apps.api import product_models as dto
from apps.api import expert_api
from apps.api.runtime_events import request_sequence
from apps.workspace.sn_cli import SnCLIError
from apps.api import file_browser
from apps.api import health
from apps.api import projects
from apps.api.schemas import (
    AddMessageRequest,
    CancelWorkflowRequest,
    ContinueWorkflowRequest,
    CreateSessionRequest,
    DeleteSessionsRequest,
    DesignDocResponse,
    DraftPreviewRequest,
    OpenFileRequest,
    ProjectSwitchRequest,
    ProjectSwitchResponse,
    ProjectSummaryRequest,
    RuntimeConfigRequest,
    RuntimeValidateRequest,
    SendRuntimeRequest,
    StartContentDeliveryWorkflowRequest,
    StartRuntimeRequest,
    UpdateSessionRuntimeRequest,
    WorkspaceResolveRequest,
)
from apps.api import workbench
from apps.workspace import project_scope
from apps.workspace.paths import WB_ROOT, agent_python_cmd


def _content_delivery(args: list[str]) -> dict:
    """经命令 id 子进程调用 workspace 的 content-delivery 状态机（跨 app 通道）。"""
    proc = subprocess.run(
        agent_python_cmd("content-delivery", *args),
        cwd=str(WB_ROOT),
        text=True,
        capture_output=True,
        check=False,
    )
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        payload = None
    if proc.returncode != 0 or not isinstance(payload, dict) or payload.get("ok") is False:
        message = (
            payload.get("error") if isinstance(payload, dict) else None
        ) or (proc.stderr or proc.stdout or f"content-delivery failed: {proc.returncode}").strip()
        error_type = payload.get("error_type") if isinstance(payload, dict) else ""
        status_code = HTTPStatus.NOT_FOUND if error_type == "FileNotFoundError" else HTTPStatus.BAD_REQUEST
        raise _api_error(RuntimeError(str(message)), status_code)
    return payload


def _api_error(exc: Exception, status_code: int = HTTPStatus.BAD_REQUEST) -> HTTPException:
    detail = str(exc).strip() or "操作未完成，请稍后重试。"
    detail = detail.replace(str(Path.home()), "<home>")
    detail = re.sub(r"/(?:Users|home)/[^/\s]+", "<home>", detail)
    detail = re.sub(
        r"(?i)\b(token|secret|password|api[_-]?key)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[redacted]",
        detail,
    )
    detail = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [redacted]", detail)

    def redact_url(match: re.Match[str]) -> str:
        try:
            parsed = urlsplit(match.group(0))
            host = parsed.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            netloc = f"{host}:{parsed.port}" if parsed.port else host
            return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
        except ValueError:
            return "<url>"

    detail = re.sub(r"https?://[^\s,;]+", redact_url, detail)
    if "[[WORKBENCH_ROUTE_" in detail:
        detail = "本地任务服务未能完成请求，请在系统状态中检查 Runtime。"
    if len(detail) > 500:
        detail = detail[:497] + "..."
    if isinstance(exc, SnCLIError):
        status_code, code, retryable = exc.status, exc.code, exc.retryable
    elif isinstance(exc, FileNotFoundError):
        status_code, code, retryable = 404, "not_found", False
    elif isinstance(exc, ValueError):
        code, retryable = "invalid_request", False
    else:
        code, retryable = "operation_failed", False
    return HTTPException(status_code=status_code, detail={"code": code, "message": detail, "retryable": retryable})


def _body(model: RuntimeConfigRequest) -> dict[str, Any]:
    return {key: value for key, value in model.model_dump().items() if value is not None}


def _project_arg(
    payload_project: str | None,
    query_project: str | None,
) -> str | None:
    payload_value = (
        payload_project.strip()
        if isinstance(payload_project, str)
        else ""
    )
    query_value = (
        query_project.strip()
        if isinstance(query_project, str)
        else ""
    )
    if payload_value and query_value and payload_value != query_value:
        raise ValueError("payload project and query project must match")
    return payload_value or query_value or None


app = FastAPI(title="个人 Agent 工作台 API", version="0.3.0", lifespan=expert_api.lifespan, responses={
    status: {"model": dto.ErrorResponse} for status in (400, 404, 409, 422, 502, 503, 504)})
app.include_router(expert_api.router, prefix="/api")
app.include_router(expert_api.router, prefix="/api/p/{project_id}", dependencies=[Depends(expert_api.project_context)], include_in_schema=False)


@app.exception_handler(expert_api.ExpertError)
async def expert_request_error(_request, exc):
    return expert_api.error(exc)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, _exc):
    # Pydantic errors include raw input, potentially credentials; never return it.
    return JSONResponse(status_code=422, content={"detail": {
        "code": "invalid_request", "message": "请求参数不符合 API 契约", "retryable": False}})


@app.exception_handler(ResponseValidationError)
async def invalid_response(_request, _exc):
    return JSONResponse(status_code=502, content={"detail": {
        "code": "invalid_product_dto", "message": "上游响应未通过产品契约校验", "retryable": False}})

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5678",
        "http://localhost:5678",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health", response_model=dto.HealthPayload, response_model_exclude_unset=True)
def get_health() -> dict:
    return health.collect_health()


@app.get("/api/state", response_model=dto.AppStatePayload, response_model_exclude_unset=True)
def get_state(
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.state_payload(project, workspace_cwd=workspace_cwd)
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/agent", response_model=dto.AgentView, response_model_exclude_unset=True)
def get_agent(
    project: str | None = Query(None),
    session_id: str | None = Query(None),
) -> dict:
    try:
        return workbench.agent_payload(project=project, session_id=session_id)
    except (FileNotFoundError, project_scope.ProjectScopeError) as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/project/switch", response_model=ProjectSwitchResponse)
def switch_project(payload: ProjectSwitchRequest) -> dict:
    try:
        return projects.switch_project(payload.project_id)
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/workspace/resolve", response_model=dto.WorkspaceView, response_model_exclude_unset=True)
def resolve_workspace(payload: WorkspaceResolveRequest) -> dict:
    try:
        return projects.resolve_workspace(payload.path, project_id=payload.project_id)
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/config/runtime", response_model=dto.RuntimeConfigPayload, response_model_exclude_unset=True)
def get_runtime_config() -> dict:
    return workbench.runtime_config_payload()


@app.post("/api/config/runtime", response_model=dto.RuntimeConfigPayload, response_model_exclude_unset=True)
def save_runtime_config(payload: RuntimeConfigRequest) -> dict:
    try:
        return workbench.save_workbench_config(_body(payload))
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/config/runtime/validate", response_model=dto.RuntimeConfigPayload, response_model_exclude_unset=True)
def validate_runtime_config(payload: RuntimeValidateRequest | None = None) -> dict:
    try:
        return workbench.validate_runtime_config(payload.model_dump() if payload else {})
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/skills", response_model=dto.SkillInventoryPayload, response_model_exclude_unset=True)
def get_skills() -> dict:
    return {"skills": workbench.list_skills()}


@app.get("/api/skills/internal/tasks", response_model=dto.TaskPanelPayload, response_model_exclude_unset=True)
def get_workbench_tasks(project: str | None = Query(None)) -> dict:
    try:
        return workbench.workbench_tasks_payload(project)
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/skills/internal/skills", response_model=dto.SkillInventoryPayload, response_model_exclude_unset=True)
def get_workbench_skills(project: str | None = Query(None)) -> dict:
    try:
        return workbench.workbench_skills_payload(project)
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/skills/internal/rules")
def get_workbench_rules() -> dict:
    try:
        return workbench.workbench_rules_payload()
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/skills/internal/rules/{name}")
def get_workbench_rule_doc(name: str) -> dict:
    try:
        return workbench.workbench_rule_doc(name)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/skills/internal/knowledge", response_model=dto.KnowledgePanelPayload, response_model_exclude_unset=True)
def get_workbench_knowledge(project: str | None = Query(None), workspace_cwd: str | None = Query(None)) -> dict:
    try:
        return workbench.workbench_knowledge_payload(project, workspace_cwd=workspace_cwd)
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/outputs", response_model=dto.OutputList, response_model_exclude_unset=True)
def get_outputs(project: str | None = Query(None), workspace_cwd: str | None = Query(None)) -> dict:
    try:
        workspace = workbench._conversation_workspace(workspace_cwd, project)
        return file_browser.list_outputs(project=workspace["project_id"], workspace_cwd=workspace["workspace_cwd"])
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/files", response_model=dto.FilePreviewPayload, response_model_exclude_unset=True)
def get_file(
    path: str = Query("outputs"),
    list: bool = Query(False),  # noqa: A002
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        workspace = workbench._conversation_workspace(workspace_cwd, project)
        kwargs = dict(project=workspace["project_id"], workspace_cwd=workspace["workspace_cwd"])
        return file_browser.list_dir(path, **kwargs) if list else file_browser.read_file(path, **kwargs)
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc


@app.post("/api/files/open")
def open_file(
    payload: OpenFileRequest,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.open_allowed_path(
            payload.path,
            project=_project_arg(payload.project, project),
            workspace_cwd=workspace_cwd,
        )
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc


@app.get("/api/kb/search")
def search_kb(query: str = "", modality: str = "all", topk: int = Query(10, ge=1, le=100), project: str | None = Query(None), workspace_cwd: str | None = Query(None)) -> dict:
    try:
        return workbench.kb_search(query, modality, topk, project=project, workspace_cwd=workspace_cwd)
    except Exception as exc:
        raise _api_error(exc) from exc


@app.get("/api/chat/sessions", response_model=dto.SessionList, response_model_exclude_unset=True)
def list_chat_sessions(
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
    scope: str = Query("current"),
) -> dict:
    try:
        return {"sessions": workbench.list_sessions(
            project,
            workspace_cwd=workspace_cwd,
            scope=scope,
        )}
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/chat/sessions", response_model=dto.SessionDetail, response_model_exclude_unset=True)
def create_chat_session(payload: CreateSessionRequest, project: str | None = Query(None)) -> dict:
    try:
        return workbench.create_session(
            payload.title,
            payload.profile,
            project=_project_arg(payload.project, project),
            session_id=payload.session_id,
            client_request_id=payload.client_request_id,
            first_message=payload.first_message,
            wait_seconds=payload.wait_seconds,
            workspace_cwd=payload.workspace_cwd,
        )
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/design/prototypes/{filename}", response_model=DesignDocResponse)
def get_design_prototype(filename: str) -> dict:
    try:
        return projects.design_doc(filename)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/chat/sessions/delete", response_model=dto.DeleteResults)
def delete_chat_sessions(
    payload: DeleteSessionsRequest,
    project: str | None = Query(None),
) -> dict:
    try:
        return workbench.delete_sessions(
            payload.session_ids,
            project=_project_arg(payload.project, project),
        )
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/chat/sessions/{session_id}", response_model=dto.SessionDetail, response_model_exclude_unset=True)
def get_chat_session(
    session_id: str,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.get_session(session_id, project=project, workspace_cwd=workspace_cwd)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/chat/sessions/{session_id}/requests/{request_id}", response_model=dto.RuntimeRun, response_model_exclude_unset=True)
def find_chat_request(session_id: str, request_id: str, project: str | None = Query(None),
                      workspace_cwd: str | None = Query(None)) -> dict:
    try:
        return workbench.find_session_request(session_id, request_id, project=project, workspace_cwd=workspace_cwd)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:
        raise _api_error(exc) from exc


@app.delete("/api/chat/sessions/{session_id}", response_model=dto.DeleteResult)
def delete_chat_session(
    session_id: str,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.delete_session(session_id, project=project, workspace_cwd=workspace_cwd)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/chat/sessions/{session_id}/messages", response_model=dto.SessionDetail, response_model_exclude_unset=True)
def add_chat_message(
    session_id: str,
    payload: AddMessageRequest,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.add_message(
            session_id,
            payload.content,
            payload.wait_seconds,
            profile=payload.profile,
            client_request_id=payload.client_request_id,
            project=project,
            target_project=payload.project,
            source_cwd=workspace_cwd,
            workspace_cwd=payload.workspace_cwd,
        )
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/chat/sessions/{session_id}/watch")
def watch_chat_session(
    session_id: str,
    request: Request,
    after_seq: str | None = Query(None, pattern=r"^[0-9]+$"),
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
):
    try:
        stream = workbench.watch_session(
            session_id,
            after_seq=request_sequence(request),
            project=project,
            workspace_cwd=workspace_cwd,
        )
        return StreamingResponse(
            stream,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/chat/sessions/{session_id}/runtime", response_model=dto.SessionSummary, response_model_exclude_unset=True)
def update_chat_session_runtime(
    session_id: str,
    payload: UpdateSessionRuntimeRequest,
    project: str | None = Query(None),
) -> dict:
    try:
        return workbench.update_session_runtime(
            session_id,
            payload.profile,
            project=project,
        )
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/chat/sessions/{session_id}/operator", response_model=dto.OperatorView, response_model_exclude_unset=True)
def get_session_operator(
    session_id: str,
    project: str | None = Query(None),
) -> dict:
    try:
        return workbench.operator_view(session_id, project=project)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/chat/sessions/{session_id}/runtime", response_model=dto.SessionSummary, response_model_exclude_unset=True)
def get_session_runtime(
    session_id: str,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.session_runtime_status(session_id, project=project, workspace_cwd=workspace_cwd)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/chat/sessions/{session_id}/runtime/logs")
def get_session_runtime_logs(
    session_id: str,
    max_bytes: int = 40_000,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.session_runtime_logs(
            session_id,
            max_bytes=max_bytes,
            project=project,
            workspace_cwd=workspace_cwd,
        )
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/chat/sessions/{session_id}/runtime/stop")
def stop_session_runtime(
    session_id: str,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.stop_session_runtime(session_id, project=project, workspace_cwd=workspace_cwd)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/content/draft")
def draft_preview(payload: DraftPreviewRequest) -> dict:
    return workbench._draft_preview(payload.brief, payload.platform, payload.style)


@app.get("/api/workflows/content-delivery/runs")
def list_content_delivery_runs(limit: int = 50) -> dict:
    return _content_delivery(["list", "--limit", str(limit)])


@app.post("/api/workflows/content-delivery/runs")
def start_content_delivery_run(payload: StartContentDeliveryWorkflowRequest) -> dict:
    return _content_delivery(
        [
            "start",
            "--brief", payload.brief,
            "--platform", payload.platform,
            "--style", payload.style,
            "--sources", json.dumps(payload.sources, ensure_ascii=False),
        ]
    )


@app.get("/api/workflows/content-delivery/runs/{run_id}")
def get_content_delivery_run(run_id: str) -> dict:
    return _content_delivery(["get", "--run-id", run_id])


@app.post("/api/workflows/content-delivery/runs/{run_id}/continue")
def continue_content_delivery_run(run_id: str, payload: ContinueWorkflowRequest) -> dict:
    return _content_delivery(
        [
            "continue",
            "--run-id", run_id,
            "--action", payload.action,
            "--payload", json.dumps(payload.payload or {}, ensure_ascii=False),
        ]
    )


@app.post("/api/workflows/content-delivery/runs/{run_id}/cancel")
def cancel_content_delivery_run(run_id: str, payload: CancelWorkflowRequest | None = None) -> dict:
    return _content_delivery(
        ["cancel", "--run-id", run_id, "--reason", payload.reason if payload else ""]
    )


@app.get("/api/runtime/runs", response_model=dto.RunList, response_model_exclude_unset=True)
def list_runtime_runs(
    project: str | None = Query(None), workspace_cwd: str | None = Query(None),
    limit: int = Query(50, ge=1, le=1000), state: str = Query(""),
    kind: str = Query(""), session_id: str = Query(""), profile_id: str = Query(""),
    before_run_id: str = Query(""),
) -> dict:
    try:
        return workbench.list_runtime_runs(project, workspace_cwd=workspace_cwd, limit=limit,
            state=state, kind=kind, session_id=session_id, profile_id=profile_id, before_run_id=before_run_id)
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/runtime/runs", response_model=dto.RuntimeRun, response_model_exclude_unset=True)
def start_runtime_run(
    payload: StartRuntimeRequest,
    project: str | None = Query(None),
) -> dict:
    try:
        return workbench.start_runtime_run(
            profile=payload.profile,
            prompt=payload.prompt,
            project=_project_arg(payload.project, project),
            workspace_cwd=payload.workspace_cwd,
        )
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/runtime/project-summary")
def run_runtime_project_summary(
    payload: ProjectSummaryRequest,
    project: str | None = Query(None),
) -> dict:
    try:
        return workbench.run_project_summary(
            payload.question,
            profile=payload.profile,
            project=_project_arg(payload.project, project),
            timeout_seconds=payload.timeout_seconds,
            max_context_bytes=payload.max_context_bytes,
        )
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/runtime/runs/{run_id}", response_model=dto.RuntimeRun, response_model_exclude_unset=True)
def get_runtime_run(
    run_id: str,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.runtime_run_status(run_id, project=project, workspace_cwd=workspace_cwd)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/runtime/runs/{run_id}/logs", response_model=dto.RuntimeLogs, response_model_exclude_unset=True)
def get_runtime_run_logs(
    run_id: str,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.runtime_run_logs(run_id, project=project, workspace_cwd=workspace_cwd)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/runtime/runs/{run_id}/send", response_model=dto.RuntimeRun, response_model_exclude_unset=True)
def send_runtime_run(
    run_id: str,
    payload: SendRuntimeRequest,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.send_runtime_run(
            run_id,
            payload.text,
            project=project,
            workspace_cwd=workspace_cwd,
        )
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.post("/api/runtime/runs/{run_id}/stop", response_model=dto.RuntimeRun, response_model_exclude_unset=True)
def stop_runtime_run(
    run_id: str,
    project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
) -> dict:
    try:
        return workbench.stop_runtime_run(run_id, project=project, workspace_cwd=workspace_cwd)
    except FileNotFoundError as exc:
        raise _api_error(exc, HTTPStatus.NOT_FOUND) from exc
    except Exception as exc:  # noqa: BLE001
        raise _api_error(exc) from exc


@app.get("/api/runtime/runs/{run_id}/events", response_model=dto.EventList,
         responses={200: {"content": {"text/event-stream": {}}}})
def get_runtime_run_events(
    run_id: str, request: Request, project: str | None = Query(None),
    workspace_cwd: str | None = Query(None),
    after_seq: str | None = Query(None, pattern=r"^[0-9]+$"),
):
    try:
        cursor = request_sequence(request)
        if "text/event-stream" in request.headers.get("accept", ""):
            return StreamingResponse(workbench.watch_runtime_run(
                run_id, after_seq=cursor, project=project, workspace_cwd=workspace_cwd),
                media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        return workbench.runtime_run_events(run_id, after_seq=cursor, project=project, workspace_cwd=workspace_cwd)
    except Exception as exc:
        raise _api_error(exc) from exc


@app.get("/", response_model=None)
def api_index():
    return {
        "ok": True,
        "message": "个人 Agent 工作台 API 已启动",
        "api_docs": "http://127.0.0.1:8765/docs",
        "web": "http://127.0.0.1:5678",
    }
