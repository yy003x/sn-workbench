"""Workbench product DTOs. OpenAPI is the only Web type source; no Runtime payload passthrough."""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from apps.api.schemas import ProjectInfo


class Product(BaseModel):
    model_config = ConfigDict(extra="ignore")

    @model_validator(mode="before")
    @classmethod
    def omit_null_defaults(cls, value):
        if not isinstance(value, dict):
            return value
        return {key: item for key, item in value.items() if item is not None or key not in cls.model_fields
                or cls.model_fields[key].is_required() or cls.model_fields[key].default is None}


class ProductError(Product):
    code: str
    message: str
    retryable: bool = False


class ErrorResponse(Product):
    detail: ProductError


class UsageView(Product):
    available: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cache_tokens: int = 0
    total_tokens: int = 0
    turns: int = 0
    turn_count: int = 0
    elapsed_seconds: int | None = None


class WorkspacePreset(Product):
    id: str
    title: str
    workspace_cwd: str
    project_id: str = ""
    overlay: Literal["project", "none"]


class ConfigFile(Product):
    name: str
    exists: bool


class WorkspaceConfigStatus(Product):
    files: list[ConfigFile] = Field(default_factory=list)


class WorkspaceView(Product):
    workspace_cwd: str
    workspace_name: str
    project_id: str = ""
    project_title: str = ""
    config_path: str = ""
    overlay: Literal["project", "none"]
    config_status: WorkspaceConfigStatus = Field(default_factory=WorkspaceConfigStatus)
    presets: list[WorkspacePreset] = Field(default_factory=list)


class RuntimeChoice(Product):
    id: str
    label: str = ""
    kind: str = ""
    ready: bool = False
    ready_for_web: bool = False
    model: str = ""
    driver: str = ""


class RuntimeConfig(Product):
    chat_profile: str = ""


class RuntimeCapability(Product):
    state: Literal["supported", "unsupported", "unknown"]
    available: bool
    confirmed: bool
    label: str = ""
    message: str = ""


class RuntimeService(Product):
    ok: bool = False
    status: str = "unavailable"
    message: str = ""
    warning_count: int = 0
    binary_available: bool = False
    contract_matches: bool = False
    server_running: bool = False
    http_ready: bool = False
    execution_ready: bool = False
    features: dict[str, bool] = Field(default_factory=dict)
    capabilities: dict[str, RuntimeCapability] = Field(default_factory=dict)


class RuntimeEffectiveConfig(Product):
    owner: str = "sn-cli"
    profile: RuntimeChoice | None = None
    status: str = "unavailable"
    reason: str = ""


class RuntimeConfigPayload(Product):
    config: RuntimeConfig = Field(default_factory=RuntimeConfig)
    effective: RuntimeEffectiveConfig = Field(default_factory=RuntimeEffectiveConfig)
    profiles: list[RuntimeChoice] = Field(default_factory=list)
    service: RuntimeService = Field(default_factory=RuntimeService)
    validation: dict[str, Any] = Field(default_factory=dict)


class OutputRef(Product):
    path: str
    label: str = ""
    name: str = ""
    type: str = ""
    status: str = ""
    size: int | None = None
    mtime: float = 0
    kind: str = ""


class RuntimeRun(Product):
    run_id: str
    session_id: str = ""
    task_id: str = ""
    project_id: str = ""
    profile_id: str = ""
    kind: str = ""
    workspace_cwd: str = ""
    state: str = ""
    status: str = ""
    settled_sequence: str = "0"
    created_at: str = ""
    updated_at: str = ""
    elapsed_seconds: int | None = None
    error_code: str = ""
    retryable: bool = False
    message: str = ""
    friendly_error: str = ""
    usage: UsageView = Field(default_factory=UsageView)
    result_text: str = ""
    ok: bool = True


class RunList(Product):
    runs: list[RuntimeRun]
    next_cursor: str | None


class RuntimeEvent(Product):
    type: str
    run_id: str = ""
    session_id: str = ""
    sequence: str
    state: str = ""


class EventList(Product):
    events: list[RuntimeEvent]


class RuntimeLogs(EventList):
    ok: bool = True
    text: str = ""


class AgentCapability(Product):
    id: str = ""
    name: str = ""
    display_name: str = ""
    label: str = ""
    description: str = ""
    short_description: str = ""
    ready: bool = False


class AgentOwner(AgentCapability):
    skill: str = ""
    skill_id: str = ""


class AgentExecution(RuntimeChoice):
    id: str = ""
    owner: str = ""
    selected_profile: RuntimeChoice | None = None
    profiles: list[RuntimeChoice] = Field(default_factory=list)


class AgentView(Product):
    id: str = ""
    name: str = ""
    mode: str = ""
    status: str = ""
    active_owner: AgentOwner | str | None = None
    execution: AgentExecution | None = None
    capabilities: list[AgentCapability] = Field(default_factory=list)
    usage: UsageView = Field(default_factory=UsageView)


class RuntimeResult(Product):
    status: str = ""
    assistant_message: str = ""
    summary: str = ""
    outputs: list[OutputRef] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class ChatMessage(Product):
    id: str = ""
    sequence: str = "0"
    role: str
    content: str
    ts: str = ""
    time: str = ""
    pending: bool = False
    turn_id: str = ""
    model: str = ""
    summary: str = ""
    artifacts: list[OutputRef] = Field(default_factory=list)
    result: RuntimeResult | None = None
    run_id: str = ""
    profile_id: str = ""
    is_error: bool = False
    routing: dict[str, Any] | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def decimal_sequence(cls, value):
        if isinstance(value, dict) and value.get("sequence") is not None:
            return {**value, "sequence": str(value["sequence"])}
        return value


class OperatorAction(Product):
    label: str
    action: str
    style: str = ""


class OperatorProgress(Product):
    title: str = ""
    current_step: str = ""
    provider: str = ""
    provider_label: str = ""
    status: str = ""
    status_label: str = ""
    activity: str = ""
    elapsed_seconds: int | None = None
    friendly_error: str = ""
    outputs: list[OutputRef] = Field(default_factory=list)
    actions: list[OperatorAction] = Field(default_factory=list)


class OperatorView(Product):
    progress: OperatorProgress = Field(default_factory=OperatorProgress)
    outputs: list[OutputRef] = Field(default_factory=list)


class ContextManifest(Product):
    profile: str = ""
    estimated_input_tokens: int = 0
    context_window_tokens: int = 0
    input_budget_tokens: int = 0
    reserved_output_tokens: int = 0
    compaction_at_tokens: int = 0
    keep_recent_turns: int = 0
    summary_enabled: bool = False
    compacted: bool = False
    capacity_source: str = ""
    projection_error: str = ""


class SessionSummary(Product):
    session_id: str
    interface: str = ""
    title: str = ""
    state: str = ""
    profile_id: str = ""
    project_id: str = ""
    project_title: str = ""
    project_root: str = ""
    updated_at: str = ""
    message_count: int = 0
    usage: UsageView = Field(default_factory=UsageView)
    active_run: RuntimeRun | None = None
    latest_run: RuntimeRun | None = None
    latest_run_state: str = ""
    workspace_cwd: str = ""
    workspace_name: str = ""
    overlay: str = "none"
    workspace: WorkspaceView | None = None
    agent: AgentView | None = None


class SessionDetail(SessionSummary):
    messages: list[ChatMessage] = Field(default_factory=list)
    events: list[dict[str, Any]] = Field(default_factory=list)
    linked_outputs: list[OutputRef] = Field(default_factory=list)
    pending_turns: list[RuntimeRun] = Field(default_factory=list)
    runtime_status: dict[str, Any] = Field(default_factory=dict)
    operator: OperatorView = Field(default_factory=OperatorView)
    latest_context: ContextManifest | None = None
    submission: RuntimeRun | None = None
    runtime: RuntimeRun | None = None
    message: ChatMessage | None = None
    deduplicated: bool = False
    routing: dict[str, Any] | None = None
    session: SessionSummary | None = None


class SessionList(Product):
    sessions: list[SessionSummary]


class DeleteResult(Product):
    ok: bool
    session_id: str = ""
    recoverable: bool = False


class DeleteResults(Product):
    ok: bool
    deleted: list[DeleteResult]
    errors: list[dict[str, str]]


class WorkbenchSkill(Product):
    name: str
    display_name: str = ""
    category: str = ""
    short_description: str = ""
    description: str = ""
    default_prompt: str = ""
    path: str = ""
    source: str = ""
    projection: str = ""
    source_exists: bool = False
    enabled: bool = False
    surface: str = ""
    scope: str = ""
    project: str | None = None
    dependencies: list[str] = Field(default_factory=list)
    explicit_user: str = ""
    projects: list[str] = Field(default_factory=list)


class SkillInventoryPayload(Product):
    source: str = ""
    schema_version: int | str | None = None
    count: int = 0
    groups: dict[str, int] = Field(default_factory=dict)
    skills: list[WorkbenchSkill] = Field(default_factory=list)


class WorkbenchTask(Product):
    id: str
    name: str
    owner_project: str = ""
    owner_app: str = ""
    skill_id: str = ""
    label: str = ""
    schedule_desc: str = ""
    status: str = ""


class TaskSummary(Product):
    total: int = 0
    enabled: int = 0
    all_projects_total: int = 0


class TaskPanelPayload(Product):
    project: ProjectInfo | None = None
    source: str = ""
    catalog_only: bool = False
    summary: TaskSummary = Field(default_factory=TaskSummary)
    tasks: list[WorkbenchTask] = Field(default_factory=list)
    runtime_runs: list[RuntimeRun] = Field(default_factory=list)


class KnowledgeDirSummary(Product):
    path: str
    exists: bool = False
    files: int = 0
    dirs: int = 0


class KnowledgePanelPayload(Product):
    project: ProjectInfo | None = None
    documents_root: str = ""
    knowledge_root: str = ""
    outputs_root: str = ""
    runs_root: str = ""
    buckets: list[KnowledgeDirSummary] = Field(default_factory=list)
    recent_outputs: list[OutputRef] = Field(default_factory=list)
    index: dict[str, KnowledgeDirSummary] = Field(default_factory=dict)


class FilePreviewPayload(Product):
    path: str = ""
    kind: str = ""
    data_url: str = ""
    text: str = ""
    truncated: bool = False
    entries: list[OutputRef] = Field(default_factory=list)
    message: str = ""


class OutputList(Product):
    entries: list[OutputRef]


class HealthCheck(Product):
    id: str
    label: str
    status: str
    detail: str


class HealthPayload(Product):
    checks: list[HealthCheck] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)
    runtime: dict[str, Any] = Field(default_factory=dict)


class DegradedSection(Product):
    id: str = ""
    section: str = ""
    label: str = ""
    message: str = ""
    detail: str = ""


class AppStatePayload(Product):
    project_root: str
    active_project: ProjectInfo | None = None
    available_projects: list[ProjectInfo] = Field(default_factory=list)
    sessions: list[SessionSummary]
    outputs: list[OutputRef]
    runtime_runs: list[RuntimeRun]
    runtime_config: RuntimeConfigPayload
    skills: list[WorkbenchSkill]
    agent: AgentView | None = None
    degraded_sections: list[DegradedSection] = Field(default_factory=list)
    workspace: WorkspaceView
    workspace_presets: list[WorkspacePreset] = Field(default_factory=list)
