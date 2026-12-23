package acpclient

import (
	"encoding/json"
	"errors"
	"fmt"
	"strings"
)

// Capabilities 是执行器在 initialize 里声明的能力（只取服务层用到的部分）。
type Capabilities struct {
	LoadSession   bool       `json:"load_session"`
	ResumeSession bool       `json:"resume_session"`
	ListSessions  bool       `json:"list_sessions"`
	CloseSession  bool       `json:"close_session"`
	Prompt        PromptCaps `json:"prompt"`
}

// PromptCaps 是 session/prompt 支持的内容类型。
type PromptCaps struct {
	Image           bool `json:"image"`
	Audio           bool `json:"audio"`
	EmbeddedContext bool `json:"embedded_context"`
}

// InitializeResult 是 initialize 的结果。
type InitializeResult struct {
	ProtocolVersion int
	Capabilities    Capabilities
	AgentName       string
	AgentVersion    string
	// AuthMethods 是执行器支持的认证方式的 id。
	AuthMethods []string
}

// Mode 是执行器的一个原生模式。
type Mode struct {
	ID          string `json:"id"`
	Name        string `json:"name"`
	Description string `json:"description,omitempty"`
}

// ModeState 是会话当前的原生模式和可选模式。
type ModeState struct {
	CurrentModeID string `json:"current_mode_id"`
	Available     []Mode `json:"available"`
}

// ConfigOption 是会话的一个配置项。分组的选项已展开。
type ConfigOption struct {
	ID          string `json:"id"`
	Name        string `json:"name"`
	Description string `json:"description,omitempty"`
	// Category 为空表示没有分类；model 和 thought_level 是服务层用到的两个分类。
	Category string `json:"category,omitempty"`
	// Type 是 select、boolean 或执行器声明的其他类型。
	Type string `json:"type"`
	// CurrentValue 是当前取值；布尔值写成 true 或 false。
	CurrentValue string        `json:"current_value"`
	Options      []ConfigValue `json:"options"`
}

// ConfigValue 是 select 配置项的一个可选值。
type ConfigValue struct {
	Value       string `json:"value"`
	Name        string `json:"name"`
	Description string `json:"description,omitempty"`
}

// Values 返回可选值列表。
func (o ConfigOption) Values() []string {
	out := make([]string, len(o.Options))
	for i, v := range o.Options {
		out[i] = v.Value
	}
	return out
}

// 服务层用到的配置项分类。
const (
	CategoryModel        = "model"
	CategoryThoughtLevel = "thought_level"
)

// FindCategory 返回第一个属于 category 的配置项。
func FindCategory(opts []ConfigOption, category string) (ConfigOption, bool) {
	for _, o := range opts {
		if o.Category == category {
			return o, true
		}
	}
	return ConfigOption{}, false
}

// SessionSetup 是 session/new、session/resume、session/load 的结果。
type SessionSetup struct {
	// SessionID 是 ACP 会话 id（resume、load 时等于请求里的 id）。
	SessionID     string
	Modes         *ModeState
	ConfigOptions []ConfigOption
}

// PromptResult 是 session/prompt 的结果。
type PromptResult struct {
	StopReason string
	// Usage 是执行器报告的用量，原样保存；没有报告时为 nil。
	Usage json.RawMessage
}

// 结束原因（ACP StopReason）。
const (
	StopEndTurn         = "end_turn"
	StopMaxTokens       = "max_tokens"
	StopMaxTurnRequests = "max_turn_requests"
	StopRefusal         = "refusal"
	StopCancelled       = "cancelled"
)

// Update 是一条（可能由多个片段合并而成的）session/update。
type Update struct {
	// Kind 是 sessionUpdate 字段，例如 agent_message_chunk、tool_call。
	Kind string
	// Raw 是 ACP 的 update 对象（params.update）；合并后的片段是同样结构的对象。
	Raw json.RawMessage
	// Text 是消息片段和思考片段的文本，其他类型为空。
	Text string
}

// 服务层关心的 update 类型。
const (
	UpdateAgentMessageChunk = "agent_message_chunk"
	UpdateAgentThoughtChunk = "agent_thought_chunk"
	UpdateToolCall          = "tool_call"
	UpdateToolCallUpdate    = "tool_call_update"
)

// PermissionOption 是审批请求里的一个选项。
type PermissionOption struct {
	ID   string `json:"optionId"`
	Name string `json:"name"`
	Kind string `json:"kind"`
}

// PermissionRequest 是 session/request_permission 的内容。
type PermissionRequest struct {
	SessionID  string
	ToolCallID string
	// ToolCall 是请求里的 toolCall 对象；缺少的 kind、title、locations、rawInput 用同一 toolCallId 之前的
	// tool_call 和 tool_call_update 补齐。
	ToolCall json.RawMessage
	// Kind 是工具调用的 kind；执行器没有给出时为空。
	Kind      string
	Title     string
	Locations []string
	Options   []PermissionOption
}

// PermissionOutcome 是对审批请求的回复。
type PermissionOutcome struct {
	// Cancelled 为 true 时回复 cancelled，否则回复选中的 OptionID。
	Cancelled bool
	OptionID  string
}

// ReadRequest 是 fs/read_text_file 的内容。Line 和 Limit 为 0 表示没有给出。
type ReadRequest struct {
	SessionID string
	Path      string
	Line      int
	Limit     int
}

// WriteRequest 是 fs/write_text_file 的内容。
type WriteRequest struct {
	SessionID string
	Path      string
	Content   string
}

// JSON-RPC 和 ACP 的错误码。
const (
	CodeInvalidRequest   = -32600
	CodeMethodNotFound   = -32601
	CodeInvalidParams    = -32602
	CodeInternalError    = -32603
	CodeAuthRequired     = -32000
	CodeResourceNotFound = -32002
)

// Error 是执行器回复的 JSON-RPC 错误，也用于回复执行器（处理器返回它时按其中的错误码回复）。
type Error struct {
	// Method 是出错的方法，只用于说明。
	Method  string
	Code    int
	Message string
	Data    json.RawMessage
}

func (e *Error) Error() string {
	var b strings.Builder
	if e.Method != "" {
		b.WriteString(e.Method + ": ")
	}
	fmt.Fprintf(&b, "%s (%d)", e.Message, e.Code)
	if len(e.Data) > 0 && string(e.Data) != "null" {
		data := string(e.Data)
		if len(data) > 500 {
			data = data[:500] + "…"
		}
		b.WriteString(" " + data)
	}
	return b.String()
}

// ErrDisconnected 表示执行器在回复之前断开了连接（进程退出或关闭了输出）。
var ErrDisconnected = errors.New("执行器已断开连接")

// ErrorCode 返回 err 里的 JSON-RPC 错误码；不是执行器的错误时返回 0。
func ErrorCode(err error) int {
	var e *Error
	if errors.As(err, &e) {
		return e.Code
	}
	return 0
}

// IsAuthRequired 报告执行器是否要求先认证（-32000）。
func IsAuthRequired(err error) bool { return ErrorCode(err) == CodeAuthRequired }

// IsMethodNotFound 报告执行器是否不支持这个方法（-32601）。
func IsMethodNotFound(err error) bool { return ErrorCode(err) == CodeMethodNotFound }
