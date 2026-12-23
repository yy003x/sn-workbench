// Package acpclient 是服务层的 ACP 客户端（执行计划 §10）。服务层只有这个包依赖 coder/acp-go-sdk：
// SDK 提供 JSON-RPC 连接（逐行 JSON、请求和回复的对应、通知按到达顺序处理、回复在它之前的通知处理完之后才返回）；
// 消息的结构由本包按 ACP 自己编码和解析，对执行器多给或少给的字段保持宽容，update 对象原样转交。
//
// 功能：握手（initialize、session/new、resume、load）、配置（set_mode、set_config_option）、prompt、cancel、close；
// session/update 的映射和 50 毫秒片段合并；把审批请求和 fs 读写交给 Handler；能力探测。
package acpclient

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"sync"
	"time"

	acp "github.com/coder/acp-go-sdk"
)

// ProtocolVersion 是服务层使用的 ACP 协议版本。
const ProtocolVersion = 1

// ClientName 是 initialize 里的 clientInfo.name。
const ClientName = "sn-workbench"

// Handler 处理执行器发给客户端的消息。一个 Conn 只有一个 Handler。
type Handler interface {
	// Update 收到一条（可能已合并的）session/update。按到达顺序调用，调用期间不能调用 Conn 的方法。
	Update(sessionID string, u Update)
	// RequestPermission 处理 session/request_permission。ctx 在执行器断开时结束。
	RequestPermission(ctx context.Context, req PermissionRequest) (PermissionOutcome, error)
	// ReadTextFile 处理 fs/read_text_file。返回 *Error 时按其中的错误码回复。
	ReadTextFile(ctx context.Context, req ReadRequest) (string, error)
	// WriteTextFile 处理 fs/write_text_file。返回 *Error 时按其中的错误码回复。
	WriteTextFile(ctx context.Context, req WriteRequest) error
}

// Options 是 New 的参数。
type Options struct {
	// Handler 不能为 nil。
	Handler Handler
	// ClientVersion 是 initialize 里的 clientInfo.version。
	ClientVersion string
	// MergeWindow 是片段合并的窗口，默认 50 毫秒。
	MergeWindow time.Duration
	// Logger 为 nil 时丢弃日志。
	Logger *slog.Logger
}

// Conn 是到一个执行器进程的 ACP 连接。
type Conn struct {
	conn    *acp.Connection
	h       Handler
	log     *slog.Logger
	version string
	merge   *merger

	mu       sync.Mutex
	suppress map[string]int          // 正在 load 的会话：回放的 update 丢弃
	tools    map[string]*toolTracker // 每个会话的工具调用
}

// New 在 w（执行器的 stdin）和 r（执行器的 stdout）上建立连接。
func New(w io.Writer, r io.Reader, opts Options) *Conn {
	if opts.Logger == nil {
		opts.Logger = slog.New(slog.DiscardHandler)
	}
	c := &Conn{
		h:        opts.Handler,
		log:      opts.Logger,
		version:  opts.ClientVersion,
		suppress: map[string]int{},
		tools:    map[string]*toolTracker{},
	}
	c.merge = newMerger(opts.MergeWindow, c.h.Update)
	c.conn = acp.NewConnection(c.handle, w, r)
	c.conn.SetLogger(opts.Logger)
	return c
}

// Done 在执行器断开连接（输出结束）后关闭。
func (c *Conn) Done() <-chan struct{} { return c.conn.Done() }

func (c *Conn) disconnected() bool {
	select {
	case <-c.conn.Done():
		return true
	default:
		return false
	}
}

// call 发一个请求并返回原始结果。错误分三类：执行器断开（ErrDisconnected）、ctx 结束（ctx 的错误）、执行器回复的错误（*Error）。
func (c *Conn) call(ctx context.Context, method string, params any) (json.RawMessage, error) {
	res, err := acp.SendRequest[json.RawMessage](c.conn, ctx, method, params)
	if err == nil {
		return res, nil
	}
	if c.disconnected() {
		return nil, fmt.Errorf("%s：%w", method, ErrDisconnected)
	}
	if ctxErr := ctx.Err(); ctxErr != nil {
		return nil, fmt.Errorf("%s：%w", method, ctxErr)
	}
	var re *acp.RequestError
	if errors.As(err, &re) {
		return nil, &Error{Method: method, Code: re.Code, Message: re.Message, Data: re.Data}
	}
	return nil, fmt.Errorf("%s：%w", method, err)
}

type implementation struct {
	Name    string `json:"name"`
	Version string `json:"version"`
}

type fsCapabilities struct {
	ReadTextFile  bool `json:"readTextFile"`
	WriteTextFile bool `json:"writeTextFile"`
}

type clientCapabilities struct {
	FS       fsCapabilities `json:"fs"`
	Terminal bool           `json:"terminal"`
}

type initializeParams struct {
	ProtocolVersion    int                `json:"protocolVersion"`
	ClientCapabilities clientCapabilities `json:"clientCapabilities"`
	ClientInfo         implementation     `json:"clientInfo"`
}

// Initialize 发送 initialize：protocolVersion 1，声明 fs 读写、不支持终端。
func (c *Conn) Initialize(ctx context.Context) (*InitializeResult, error) {
	raw, err := c.call(ctx, acp.AgentMethodInitialize, initializeParams{
		ProtocolVersion:    ProtocolVersion,
		ClientCapabilities: clientCapabilities{FS: fsCapabilities{ReadTextFile: true, WriteTextFile: true}},
		ClientInfo:         implementation{Name: ClientName, Version: c.version},
	})
	if err != nil {
		return nil, err
	}
	var resp struct {
		ProtocolVersion   json.RawMessage `json:"protocolVersion"`
		AgentCapabilities struct {
			LoadSession        bool `json:"loadSession"`
			PromptCapabilities struct {
				Image           bool `json:"image"`
				Audio           bool `json:"audio"`
				EmbeddedContext bool `json:"embeddedContext"`
			} `json:"promptCapabilities"`
			SessionCapabilities map[string]json.RawMessage `json:"sessionCapabilities"`
		} `json:"agentCapabilities"`
		AgentInfo *struct {
			Name    string `json:"name"`
			Version string `json:"version"`
		} `json:"agentInfo"`
		AuthMethods []struct {
			ID string `json:"id"`
		} `json:"authMethods"`
	}
	if err := json.Unmarshal(raw, &resp); err != nil {
		return nil, fmt.Errorf("initialize 的回复无法解析：%w", err)
	}
	sc := resp.AgentCapabilities.SessionCapabilities
	has := func(k string) bool { v, ok := sc[k]; return ok && string(v) != "null" }
	res := &InitializeResult{
		Capabilities: Capabilities{
			LoadSession:   resp.AgentCapabilities.LoadSession,
			ResumeSession: has("resume"),
			ListSessions:  has("list"),
			CloseSession:  has("close"),
			Prompt: PromptCaps{
				Image:           resp.AgentCapabilities.PromptCapabilities.Image,
				Audio:           resp.AgentCapabilities.PromptCapabilities.Audio,
				EmbeddedContext: resp.AgentCapabilities.PromptCapabilities.EmbeddedContext,
			},
		},
	}
	json.Unmarshal(resp.ProtocolVersion, &res.ProtocolVersion) // 只用于说明，不做版本判断
	if resp.AgentInfo != nil {
		res.AgentName, res.AgentVersion = resp.AgentInfo.Name, resp.AgentInfo.Version
	}
	for _, m := range resp.AuthMethods {
		res.AuthMethods = append(res.AuthMethods, m.ID)
	}
	return res, nil
}

// emptyServers 让 mcpServers 总是编码为 []。
var emptyServers = []struct{}{}

// Meta 是 session/new、session/resume、session/load 的 _meta 字段（注册表的 session_meta），为空时不发送。
type Meta map[string]any

type newSessionParams struct {
	Cwd        string     `json:"cwd"`
	McpServers []struct{} `json:"mcpServers"`
	Meta       Meta       `json:"_meta,omitempty"`
}

type resumeSessionParams struct {
	SessionID  string     `json:"sessionId"`
	Cwd        string     `json:"cwd"`
	McpServers []struct{} `json:"mcpServers"`
	Meta       Meta       `json:"_meta,omitempty"`
}

// NewSession 发送 session/new：cwd 为工作区，mcpServers 为空数组；meta 不为空时作为 _meta 发送。
func (c *Conn) NewSession(ctx context.Context, cwd string, meta Meta) (*SessionSetup, error) {
	raw, err := c.call(ctx, acp.AgentMethodSessionNew, newSessionParams{Cwd: cwd, McpServers: emptyServers, Meta: meta})
	if err != nil {
		return nil, err
	}
	setup, err := parseSetup(raw)
	if err != nil {
		return nil, fmt.Errorf("session/new 的回复无法解析：%w", err)
	}
	if setup.SessionID == "" {
		return nil, errors.New("session/new 的回复缺少 sessionId")
	}
	return setup, nil
}

// ResumeSession 发送 session/resume：{sessionId, cwd, mcpServers: []}。执行器不回放历史。
func (c *Conn) ResumeSession(ctx context.Context, sessionID, cwd string, meta Meta) (*SessionSetup, error) {
	raw, err := c.call(ctx, acp.AgentMethodSessionResume, resumeSessionParams{SessionID: sessionID, Cwd: cwd, McpServers: emptyServers, Meta: meta})
	if err != nil {
		return nil, err
	}
	setup, err := parseSetup(raw)
	if err != nil {
		return nil, fmt.Errorf("session/resume 的回复无法解析：%w", err)
	}
	setup.SessionID = sessionID
	return setup, nil
}

// LoadSession 发送 session/load。执行器在回复之前回放的历史 update 一律丢弃，不交给 Handler。
func (c *Conn) LoadSession(ctx context.Context, sessionID, cwd string, meta Meta) (*SessionSetup, error) {
	c.mu.Lock()
	c.suppress[sessionID]++
	c.mu.Unlock()
	// SDK 保证：回复返回时，回复之前到达的通知都已处理完，所以回放的 update 都在这期间被丢弃。
	raw, err := c.call(ctx, acp.AgentMethodSessionLoad, resumeSessionParams{SessionID: sessionID, Cwd: cwd, McpServers: emptyServers, Meta: meta})
	c.mu.Lock()
	if c.suppress[sessionID]--; c.suppress[sessionID] <= 0 {
		delete(c.suppress, sessionID)
	}
	c.mu.Unlock()
	c.merge.drop(sessionID)
	if err != nil {
		return nil, err
	}
	setup, err := parseSetup(raw)
	if err != nil {
		return nil, fmt.Errorf("session/load 的回复无法解析：%w", err)
	}
	setup.SessionID = sessionID
	return setup, nil
}

// SetMode 发送 session/set_mode。
func (c *Conn) SetMode(ctx context.Context, sessionID, modeID string) error {
	_, err := c.call(ctx, acp.AgentMethodSessionSetMode, struct {
		SessionID string `json:"sessionId"`
		ModeID    string `json:"modeId"`
	}{sessionID, modeID})
	return err
}

// SetConfigOption 发送 session/set_config_option，返回执行器回复的全部配置项（回复里没有时为 nil）。
// value 为布尔值时按布尔配置项发送；其他标量转成字符串，按 select 发送。
func (c *Conn) SetConfigOption(ctx context.Context, sessionID, configID string, value any) ([]ConfigOption, error) {
	var params any
	switch v := value.(type) {
	case bool:
		params = struct {
			SessionID string `json:"sessionId"`
			ConfigID  string `json:"configId"`
			Type      string `json:"type"`
			Value     bool   `json:"value"`
		}{sessionID, configID, "boolean", v}
	default:
		params = struct {
			SessionID string `json:"sessionId"`
			ConfigID  string `json:"configId"`
			Value     string `json:"value"`
		}{sessionID, configID, fmt.Sprint(v)}
	}
	raw, err := c.call(ctx, acp.AgentMethodSessionSetConfigOption, params)
	if err != nil {
		return nil, err
	}
	var resp struct {
		ConfigOptions json.RawMessage `json:"configOptions"`
	}
	if len(raw) == 0 || string(raw) == "null" || json.Unmarshal(raw, &resp) != nil || len(resp.ConfigOptions) == 0 {
		return nil, nil
	}
	return parseConfigOptions(resp.ConfigOptions)
}

type promptParams struct {
	SessionID string        `json:"sessionId"`
	Prompt    []textContent `json:"prompt"`
}

// Prompt 发送 session/prompt（内容为一个文本块），不设超时，直到执行器回复或断开。
// 返回之前，这一轮所有的 update 都已交给 Handler（包括还在合并窗口里的片段）。
func (c *Conn) Prompt(ctx context.Context, sessionID, text string) (*PromptResult, error) {
	raw, err := c.call(ctx, acp.AgentMethodSessionPrompt, promptParams{
		SessionID: sessionID,
		Prompt:    []textContent{{Type: "text", Text: text}},
	})
	c.merge.flush(sessionID)
	if err != nil {
		return nil, err
	}
	var resp struct {
		StopReason string          `json:"stopReason"`
		Usage      json.RawMessage `json:"usage"`
	}
	if err := json.Unmarshal(raw, &resp); err != nil {
		return nil, fmt.Errorf("session/prompt 的回复无法解析：%w", err)
	}
	res := &PromptResult{StopReason: resp.StopReason}
	if len(resp.Usage) > 0 && string(resp.Usage) != "null" {
		res.Usage = resp.Usage
	}
	return res, nil
}

// Cancel 发送 session/cancel 通知。
func (c *Conn) Cancel(ctx context.Context, sessionID string) error {
	return c.conn.SendNotification(ctx, acp.AgentMethodSessionCancel, struct {
		SessionID string `json:"sessionId"`
	}{sessionID})
}

// CloseSession 发送 session/close。
func (c *Conn) CloseSession(ctx context.Context, sessionID string) error {
	_, err := c.call(ctx, acp.AgentMethodSessionClose, struct {
		SessionID string `json:"sessionId"`
	}{sessionID})
	c.merge.flush(sessionID)
	return err
}

// parseSetup 解析 session/new、resume、load 的回复。
func parseSetup(raw json.RawMessage) (*SessionSetup, error) {
	setup := &SessionSetup{}
	if len(raw) == 0 || string(raw) == "null" {
		return setup, nil
	}
	var resp struct {
		SessionID string          `json:"sessionId"`
		Modes     json.RawMessage `json:"modes"`
		Config    json.RawMessage `json:"configOptions"`
	}
	if err := json.Unmarshal(raw, &resp); err != nil {
		return nil, err
	}
	setup.SessionID = resp.SessionID
	if len(resp.Modes) > 0 && string(resp.Modes) != "null" {
		var ms struct {
			CurrentModeID  string `json:"currentModeId"`
			AvailableModes []struct {
				ID          string `json:"id"`
				Name        string `json:"name"`
				Description string `json:"description"`
			} `json:"availableModes"`
		}
		if err := json.Unmarshal(resp.Modes, &ms); err != nil {
			return nil, fmt.Errorf("modes：%w", err)
		}
		state := &ModeState{CurrentModeID: ms.CurrentModeID, Available: []Mode{}}
		for _, m := range ms.AvailableModes {
			state.Available = append(state.Available, Mode{ID: m.ID, Name: m.Name, Description: m.Description})
		}
		setup.Modes = state
	}
	if len(resp.Config) > 0 && string(resp.Config) != "null" {
		opts, err := parseConfigOptions(resp.Config)
		if err != nil {
			return nil, err
		}
		setup.ConfigOptions = opts
	}
	return setup, nil
}

// parseConfigOptions 解析 configOptions：select 的选项可以分组（展开），currentValue 可以是字符串或布尔值。
func parseConfigOptions(raw json.RawMessage) ([]ConfigOption, error) {
	var items []struct {
		ID           string          `json:"id"`
		Name         string          `json:"name"`
		Description  string          `json:"description"`
		Category     string          `json:"category"`
		Type         string          `json:"type"`
		CurrentValue json.RawMessage `json:"currentValue"`
		Options      json.RawMessage `json:"options"`
	}
	if err := json.Unmarshal(raw, &items); err != nil {
		return nil, fmt.Errorf("configOptions：%w", err)
	}
	out := make([]ConfigOption, 0, len(items))
	for _, it := range items {
		o := ConfigOption{ID: it.ID, Name: it.Name, Description: it.Description, Category: it.Category, Type: it.Type, Options: []ConfigValue{}}
		var s string
		var b bool
		switch {
		case json.Unmarshal(it.CurrentValue, &s) == nil:
			o.CurrentValue = s
		case json.Unmarshal(it.CurrentValue, &b) == nil:
			o.CurrentValue = fmt.Sprint(b)
		}
		var entries []json.RawMessage
		if len(it.Options) > 0 && json.Unmarshal(it.Options, &entries) == nil {
			for _, e := range entries {
				var v struct {
					Value       *string `json:"value"`
					Name        string  `json:"name"`
					Description string  `json:"description"`
					Options     []struct {
						Value       string `json:"value"`
						Name        string `json:"name"`
						Description string `json:"description"`
					} `json:"options"`
				}
				if json.Unmarshal(e, &v) != nil {
					continue
				}
				if v.Value != nil {
					o.Options = append(o.Options, ConfigValue{Value: *v.Value, Name: v.Name, Description: v.Description})
					continue
				}
				for _, g := range v.Options { // 分组
					o.Options = append(o.Options, ConfigValue{Value: g.Value, Name: g.Name, Description: g.Description})
				}
			}
		}
		out = append(out, o)
	}
	return out, nil
}
