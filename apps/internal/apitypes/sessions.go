package apitypes

import "encoding/json"

// 会话状态（执行计划 §6）。
const (
	SessionStarting = "starting"
	SessionReady    = "ready"
	SessionBusy     = "busy"
	SessionDetached = "detached"
	SessionFailed   = "failed"
	SessionClosed   = "closed"
)

// 轮次状态（执行计划 §6）。
const (
	TurnQueued           = "queued"
	TurnRunning          = "running"
	TurnAwaitingApproval = "awaiting_approval"
	TurnSucceeded        = "succeeded"
	TurnFailed           = "failed"
	TurnCanceled         = "canceled"
	TurnInterrupted      = "interrupted"
)

// 审批状态和决定者（执行计划 §7）。
const (
	PermissionPending  = "pending"
	PermissionResolved = "resolved"
	PermissionExpired  = "expired"

	DecidedByPolicy   = "policy"
	DecidedByUser     = "user"
	DecidedByTimeout  = "timeout"
	DecidedByShutdown = "shutdown"
)

// 轮次和会话的错误码（Turn.error.code、Session.last_error.code）。
const (
	// ErrAgentError 是执行器对 session/prompt 回复了 JSON-RPC 错误。
	ErrAgentError = "agent_error"
	// ErrAgentCrashed 是执行器进程在轮次中途退出，message 附 stderr 的最后几行。
	ErrAgentCrashed = "agent_crashed"
	// ErrAgentAuthRequired 是执行器要求先登录。
	ErrAgentAuthRequired = "agent_auth_required"
	// ErrAgentStartFailed 是执行器进程启动或握手（initialize、session/new、resume、load）失败。
	ErrAgentStartFailed = "agent_start_failed"
	// ErrConfigRejected 是执行器拒绝了权限档映射、model 或 effort 的设置。
	ErrConfigRejected = "config_rejected"
	// ErrRefusal 是执行器以 refusal 结束轮次。
	ErrRefusal = "refusal"
	// ErrPermissionRejected 是执行器在审批被拒绝（策略、用户或超时）后自己以 cancelled 结束轮次。
	ErrPermissionRejected = "permission_rejected"
	// ErrAgentCancelled 是服务没有发 session/cancel、这一轮也没有被拒绝的审批，执行器却以 cancelled 结束轮次。
	ErrAgentCancelled = "agent_cancelled"
	// ErrResumeUnsupported 是执行器既不支持 resume 也不支持 load，无法续接。
	ErrResumeUnsupported = "resume_unsupported"
)

// ErrorInfo 是轮次或会话的错误。
type ErrorInfo struct {
	_       struct{} `nullable:"true"`
	Code    string   `json:"code" doc:"错误码，例如 agent_crashed、agent_error、config_rejected"`
	Message string   `json:"message"`
}

// Session 是一个会话。
type Session struct {
	ID        string  `json:"id" example:"ses_ABCDEFGHIJKLMNOPQRSTUVWXYZ"`
	Agent     string  `json:"agent" doc:"执行器 id"`
	Workspace string  `json:"workspace" doc:"工作区（已解析符号链接的绝对路径）"`
	Mode      string  `json:"mode" enum:"read-only,workspace-write,ask,full-access" doc:"权限档"`
	Model     *string `json:"model" doc:"指定的模型；为 null 表示用执行器的默认值"`
	Effort    *string `json:"effort" doc:"指定的推理强度；为 null 表示用执行器的默认值"`
	Title     *string `json:"title"`
	Status    string  `json:"status" enum:"starting,ready,busy,detached,failed,closed"`
	// ACPSessionID 是执行器那边的会话 id，进程启动并握手成功后才有。
	ACPSessionID       *string    `json:"acp_session_id" doc:"执行器那边的 ACP 会话 id"`
	LastError          *ErrorInfo `json:"last_error" doc:"最近一次让会话变为 failed 或 detached 的错误；会话恢复正常后清空"`
	CreatedAt          string     `json:"created_at" format:"date-time"`
	UpdatedAt          string     `json:"updated_at" format:"date-time"`
	ClosedAt           *string    `json:"closed_at" format:"date-time"`
	TurnCount          int        `json:"turn_count"`
	PendingPermissions int        `json:"pending_permissions" doc:"等待用户审批的数量"`
}

// Turn 是会话里的一轮对话。
type Turn struct {
	ID         string     `json:"id" example:"trn_ABCDEFGHIJKLMNOPQRSTUVWXYZ"`
	SessionID  string     `json:"session_id"`
	Index      int        `json:"index" doc:"会话内的序号，从 1 开始"`
	Prompt     string     `json:"prompt"`
	Status     string     `json:"status" enum:"queued,running,awaiting_approval,succeeded,failed,canceled,interrupted"`
	StopReason *string    `json:"stop_reason" doc:"执行器给出的结束原因，例如 end_turn、cancelled"`
	ResultText *string    `json:"result_text" doc:"这一轮所有消息片段拼接起来的文本，轮次结束时写入"`
	Error      *ErrorInfo `json:"error"`
	// Usage 是执行器报告的用量，原样保存。
	Usage      json.RawMessage `json:"usage" doc:"执行器报告的用量（原样）；没有报告时为 null"`
	CreatedAt  string          `json:"created_at" format:"date-time"`
	StartedAt  *string         `json:"started_at" format:"date-time"`
	FinishedAt *string         `json:"finished_at" format:"date-time"`
}

// Permission 是一次审批请求。
type Permission struct {
	ID        string `json:"id" example:"prm_ABCDEFGHIJKLMNOPQRSTUVWXYZ"`
	SessionID string `json:"session_id"`
	TurnID    string `json:"turn_id"`
	// ToolCall 是执行器的 toolCall 对象（缺少的 kind、title、locations、rawInput 已用之前的 tool_call 补齐）。
	ToolCall         json.RawMessage    `json:"tool_call" doc:"ACP 的 toolCall 对象"`
	Options          []PermissionOption `json:"options"`
	Status           string             `json:"status" enum:"pending,resolved,expired"`
	DecisionOptionID *string            `json:"decision_option_id" doc:"回复执行器的选项；为 null 且状态不是 pending 时表示回复了 cancelled"`
	DecidedBy        *string            `json:"decided_by" enum:"policy,user,timeout,shutdown"`
	CreatedAt        string             `json:"created_at" format:"date-time"`
	ExpiresAt        *string            `json:"expires_at" format:"date-time" doc:"等待用户审批的截止时间；由策略决定的为 null"`
	DecidedAt        *string            `json:"decided_at" format:"date-time"`
}

// PermissionOption 是审批请求里的一个选项。
type PermissionOption struct {
	OptionID string `json:"optionId"`
	Name     string `json:"name"`
	Kind     string `json:"kind" doc:"allow_once、allow_always、reject_once 或 reject_always"`
}

// CreateSessionRequest 是 POST /api/sessions 的请求体。
type CreateSessionRequest struct {
	Agent     string  `json:"agent" minLength:"1" doc:"执行器 id，见 GET /api/agents"`
	Workspace string  `json:"workspace" minLength:"1" doc:"工作区的绝对路径，必须在允许的根目录内"`
	Prompt    *string `json:"prompt,omitempty" doc:"第一轮的指令；不给时只创建会话（返回 201）"`
	Model     *string `json:"model,omitempty" doc:"模型，取值见执行器 category 为 model 的配置项"`
	Effort    *string `json:"effort,omitempty" doc:"推理强度，取值见执行器 category 为 thought_level 的配置项"`
	Mode      string  `json:"mode,omitempty" enum:"read-only,workspace-write,ask,full-access" default:"read-only" doc:"权限档，默认 read-only"`
	Title     *string `json:"title,omitempty" doc:"标题；不给时取第一轮指令的第一行"`
}

// CreateTurnRequest 是 POST /api/sessions/{id}/turns 的请求体。
type CreateTurnRequest struct {
	Prompt string `json:"prompt" minLength:"1"`
}

// PatchSessionRequest 是 PATCH /api/sessions/{id} 的请求体；没给的字段不变。
type PatchSessionRequest struct {
	Model  *string `json:"model,omitempty"`
	Effort *string `json:"effort,omitempty"`
	Mode   *string `json:"mode,omitempty" enum:"read-only,workspace-write,ask,full-access"`
	Title  *string `json:"title,omitempty" doc:"空字符串表示清除标题"`
}

// CancelRequest 是 POST /api/sessions/{id}/cancel 的请求体。
type CancelRequest struct {
	TurnID *string `json:"turn_id,omitempty" doc:"要取消的轮次；不给时取消运行中和排队中的全部轮次"`
}

// CancelResult 是取消的结果。
type CancelResult struct {
	CanceledTurns []string `json:"canceled_turns" doc:"最终状态为 canceled 的轮次"`
}

// DecisionRequest 是 POST /api/sessions/{id}/permissions/{permissionId} 的请求体。
type DecisionRequest struct {
	OptionID string `json:"optionId" minLength:"1" doc:"执行器给出的任一选项，包括 always 类选项"`
}

// SessionCreated 是只创建会话（没有 prompt）时的响应（201）。
type SessionCreated struct {
	Session Session `json:"session"`
}

// TurnResult 是新建会话和追问的响应：异步时为 202；?wait 时轮次结束或等待审批为 200，等待超时为 202。
type TurnResult struct {
	Session            Session      `json:"session"`
	Turn               Turn         `json:"turn"`
	PendingPermissions []Permission `json:"pending_permissions" doc:"这个会话等待审批的请求"`
}

// StreamEnvelope 是 ?stream=1 的 session 事件和 end 事件的 data。
type StreamEnvelope struct {
	Session Session `json:"session"`
	Turn    Turn    `json:"turn"`
}

// SessionDetail 是 GET /api/sessions/{id} 的响应。
type SessionDetail struct {
	Session            Session      `json:"session"`
	Turns              []Turn       `json:"turns" doc:"最近 20 轮，按序号升序"`
	PendingPermissions []Permission `json:"pending_permissions"`
}

// SessionList 是 GET /api/sessions 的响应。
type SessionList struct {
	Sessions   []Session `json:"sessions" doc:"按 updated_at 倒序"`
	NextCursor *string   `json:"next_cursor" doc:"下一页的游标；没有下一页时为 null"`
}

// EventPage 是 GET /api/sessions/{id}/events 的 JSON 响应。
type EventPage struct {
	Events    []Event `json:"events"`
	NextAfter int64   `json:"next_after" doc:"下一页的 after 参数（本页最后一条事件的 seq；没有事件时等于请求的 after）"`
}

// StderrLine 是 agent.stderr 事件的 data。
type StderrLine struct {
	Line    string `json:"line" doc:"一行 stderr（已脱敏，最多 2 KB）"`
	Dropped int    `json:"dropped,omitempty" doc:"因为限速，在这一行之前被略去的行数（完整内容见会话的 stderr 日志）"`
}

// Agent 是一个执行器。
type Agent struct {
	ID                string             `json:"id"`
	Name              string             `json:"name"`
	Available         bool               `json:"available" doc:"命令和 requires 是否都找得到"`
	UnavailableReason *string            `json:"unavailable_reason"`
	InstallHint       *string            `json:"install_hint"`
	Modes             []string           `json:"modes" doc:"对这个执行器开放的权限档"`
	Isolation         string             `json:"isolation" enum:"full,partial"`
	SandboxedExec     bool               `json:"sandboxed_exec"`
	Capabilities      *AgentCapabilities `json:"capabilities" doc:"探测到的能力；还没有成功探测时为 null"`
	ConfigOptions     []ConfigOption     `json:"config_options" doc:"探测到的配置项，model 和 effort 的取值来自这里"`
	NativeModes       []NativeMode       `json:"native_modes" doc:"执行器自己的模式"`
	ProbedAt          *string            `json:"probed_at" format:"date-time"`
	ProbeError        *string            `json:"probe_error" doc:"最近一次探测失败的原因"`
}

// AgentCapabilities 是执行器的能力。
type AgentCapabilities struct {
	_             struct{}           `nullable:"true"`
	LoadSession   bool               `json:"load_session"`
	ResumeSession bool               `json:"resume_session"`
	ListSessions  bool               `json:"list_sessions"`
	CloseSession  bool               `json:"close_session"`
	Prompt        PromptCapabilities `json:"prompt"`
}

// PromptCapabilities 是 session/prompt 支持的内容类型。
type PromptCapabilities struct {
	Image           bool `json:"image"`
	Audio           bool `json:"audio"`
	EmbeddedContext bool `json:"embedded_context"`
}

// ConfigOption 是执行器的一个配置项。
type ConfigOption struct {
	ID           string              `json:"id"`
	Name         string              `json:"name"`
	Category     *string             `json:"category" doc:"model、thought_level 等；没有分类时为 null"`
	Type         string              `json:"type" doc:"select、boolean 或执行器声明的其他类型"`
	CurrentValue *string             `json:"current_value" doc:"探测时的取值；布尔值写成 true 或 false"`
	Options      []ConfigOptionValue `json:"options"`
}

// ConfigOptionValue 是配置项的一个可选值。
type ConfigOptionValue struct {
	Value       string  `json:"value"`
	Name        string  `json:"name"`
	Description *string `json:"description"`
}

// NativeMode 是执行器自己的一个模式。
type NativeMode struct {
	ID   string `json:"id"`
	Name string `json:"name"`
}

// AgentList 是 GET /api/agents 的响应。
type AgentList struct {
	Agents []Agent `json:"agents"`
}
