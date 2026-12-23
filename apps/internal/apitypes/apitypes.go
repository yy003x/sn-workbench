// Package apitypes 定义 HTTP API 的请求和响应结构。JSON 字段名与执行计划 §8 一致；
// OpenAPI 文档由这些类型生成，交互层的 TypeScript 类型再由 OpenAPI 生成。
//
// 时间一律是 UTC 的 RFC 3339 字符串（毫秒精度），可能为空的时间用 *string（null）。
// 列表字段不会是 null。
package apitypes

import (
	"encoding/json"
	"time"

	"sn-workbench/apps/internal/store"
)

// Health 是 GET /api/health 的响应。
type Health struct {
	OK      bool   `json:"ok"`
	Version string `json:"version" doc:"可执行文件的版本"`
	UptimeS int64  `json:"uptime_s" doc:"服务已运行的秒数"`
}

// Config 是 GET /api/config 的响应：生效的配置，含解析后的路径，不含 token。
type Config struct {
	DataDir        string         `json:"data_dir" doc:"数据目录（绝对路径）"`
	ConfigFile     string         `json:"config_file" doc:"生效的配置文件；为空表示只用内置默认值"`
	Listen         ConfigListen   `json:"listen"`
	RootDir        string         `json:"root_dir" doc:"仓库根目录，交互层和执行器的安装位置由它推出"`
	WorkspaceRoots []string       `json:"workspace_roots" doc:"允许的工作区根目录（已解析符号链接）"`
	AgentsFile     string         `json:"agents_file" doc:"执行器注册表文件；为空表示内置注册表"`
	AgentEnv       ConfigAgentEnv `json:"agent_env"`
	Policy         ConfigPolicy   `json:"policy"`
	Limits         ConfigLimits   `json:"limits"`
}

// ConfigListen 是实际的监听地址。
type ConfigListen struct {
	TCP  string `json:"tcp" doc:"实际的 TCP 监听地址；为空表示没有开 TCP"`
	Unix string `json:"unix" doc:"Unix socket 路径"`
}

// ConfigAgentEnv 是执行器环境变量的基础白名单。
type ConfigAgentEnv struct {
	Allow []string `json:"allow"`
}

// ConfigPolicy 是权限相关的开关。
type ConfigPolicy struct {
	AllowFullAccess bool `json:"allow_full_access"`
	AllowFetch      bool `json:"allow_fetch"`
}

// ConfigLimits 是各项上限。时长为 Go 时长字符串，例如 15m、1h30m。
type ConfigLimits struct {
	MaxRunningTurns int    `json:"max_running_turns"`
	MaxLiveSessions int    `json:"max_live_sessions"`
	MaxQueuedTurns  int    `json:"max_queued_turns" doc:"每个会话"`
	IdleTimeout     string `json:"idle_timeout" example:"15m"`
	ApprovalTimeout string `json:"approval_timeout" example:"10m"`
	MaxWait         string `json:"max_wait" example:"30m"`
	PromptMaxBytes  int64  `json:"prompt_max_bytes"`
	RequestMaxBytes int64  `json:"request_max_bytes"`
}

// DirListing 是 GET /api/fs/dirs 的响应。
type DirListing struct {
	Path    string     `json:"path" doc:"列出的目录（已解析符号链接）"`
	Parent  *string    `json:"parent" doc:"上一级目录；已经是根目录时为 null"`
	Entries []DirEntry `json:"entries"`
}

// DirEntry 是目录列表里的一个子目录。
type DirEntry struct {
	Name  string `json:"name"`
	Path  string `json:"path"`
	IsGit bool   `json:"is_git" doc:"目录下是否有 .git"`
}

// AuthCode 是 POST /api/auth/code 的响应。
type AuthCode struct {
	Code      string `json:"code" doc:"一次性登录码，60 秒内有效"`
	URL       string `json:"url" doc:"在浏览器里打开即可登录的网址，使用实际的 TCP 监听地址"`
	ExpiresAt string `json:"expires_at" format:"date-time"`
}

// Event 是一条事件（GET /api/sessions/{id}/events 的元素，也是 SSE 的 data）。
type Event struct {
	Seq       int64           `json:"seq" doc:"全局递增的序号，也是 SSE 的 id"`
	SessionID string          `json:"session_id"`
	TurnID    *string         `json:"turn_id" doc:"和具体轮次无关时为 null"`
	Type      string          `json:"type" doc:"事件类型，例如 turn.started、agent.update"`
	Data      json.RawMessage `json:"data" doc:"事件内容，结构随类型不同"`
	CreatedAt string          `json:"created_at" format:"date-time"`
}

// FromEvent 把库里的事件转换为 API 结构。
func FromEvent(ev store.Event) Event {
	data := ev.Data
	if len(data) == 0 {
		data = json.RawMessage("{}")
	}
	return Event{
		Seq:       ev.Seq,
		SessionID: ev.SessionID,
		TurnID:    OptString(ev.TurnID),
		Type:      ev.Type,
		Data:      data,
		CreatedAt: Time(ev.CreatedAt),
	}
}

// Time 把时间格式化为 API 使用的字符串（UTC、毫秒精度）。
func Time(t time.Time) string { return store.FormatTime(t) }

// OptTime 把可能为零值的时间格式化为 *string，零值为 nil（JSON 的 null）。
func OptTime(t time.Time) *string {
	if t.IsZero() {
		return nil
	}
	s := Time(t)
	return &s
}

// OptString 把空字符串转换为 nil（JSON 的 null）。
func OptString(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}
