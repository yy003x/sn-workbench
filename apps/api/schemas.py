"""Pydantic request schemas for the workbench API.

Public requests intentionally expose Workbench product concepts only. Runtime
provider implementation details belong to ``sn-cli`` profiles and must not be
accepted from the browser.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ProductRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkspaceResolveRequest(ProductRequest):
    path: str
    project_id: str | None = None


class CreateSessionRequest(ProductRequest):
    session_id: str = ""
    client_request_id: str = ""
    title: str = ""
    first_message: str = ""
    profile: str | None = None
    project: str | None = None
    workspace_cwd: str | None = None
    wait_seconds: float = 0


class DeleteSessionsRequest(ProductRequest):
    session_ids: list[str] = Field(default_factory=list)
    project: str | None = None


class AddMessageRequest(ProductRequest):
    content: str
    project: str | None = None
    client_request_id: str = ""
    profile: str | None = None
    workspace_cwd: str | None = None
    wait_seconds: float = 0


class UpdateSessionRuntimeRequest(ProductRequest):
    profile: str | None = None


class RuntimeConfigRequest(ProductRequest):
    chat_profile: str | None = None


class RuntimeValidateRequest(ProductRequest):
    profile: str | None = None


class ProjectSwitchRequest(BaseModel):
    project_id: str


class ProjectInfo(BaseModel):
    id: str
    title: str
    root: str
    config: str
    documents_root: str
    outputs_root: str
    knowledge_root: str


class ProjectSwitchResponse(BaseModel):
    ok: bool
    project_id: str
    project_root: str
    project: ProjectInfo
    available_projects: list[ProjectInfo]
    config_status: dict


class DesignDocResponse(BaseModel):
    path: str
    content: str
    title: str | None = None
    prototype_id: str | None = None
    status: str | None = None
    phase: int | str | None = None


class OpenFileRequest(BaseModel):
    path: str
    project: str | None = None


class DraftPreviewRequest(BaseModel):
    brief: str
    platform: str = "xiaohongshu"
    style: str = "知识科普"


class StartContentDeliveryWorkflowRequest(BaseModel):
    brief: str
    platform: str = "xiaohongshu"
    style: str = "知识科普"
    sources: list[dict] = Field(default_factory=list)


class ContinueWorkflowRequest(BaseModel):
    action: str
    payload: dict = Field(default_factory=dict)


class CancelWorkflowRequest(BaseModel):
    reason: str = ""


class StartRuntimeRequest(ProductRequest):
    profile: str | None = None
    prompt: str = "请输出一个简短状态。"
    project: str | None = None
    workspace_cwd: str | None = None


class ProjectSummaryRequest(BaseModel):
    question: str = "看下当前项目实现了什么"
    profile: str | None = None
    project: str | None = None
    timeout_seconds: int = 300
    max_context_bytes: int = 60_000


class SendRuntimeRequest(ProductRequest):
    text: str
