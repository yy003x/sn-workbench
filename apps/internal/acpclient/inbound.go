package acpclient

import (
	"context"
	"encoding/json"
	"errors"
	"sync"

	acp "github.com/coder/acp-go-sdk"
)

// handle 分发执行器发来的请求和通知。客户端不支持的方法（终端、elicitation 等）回复 -32601。
func (c *Conn) handle(ctx context.Context, method string, params json.RawMessage) (any, *acp.RequestError) {
	switch method {
	case acp.ClientMethodSessionUpdate:
		c.onUpdate(params)
		return nil, nil
	case acp.ClientMethodSessionRequestPermission:
		return c.onPermission(ctx, params)
	case acp.ClientMethodFsReadTextFile:
		return c.onReadTextFile(ctx, params)
	case acp.ClientMethodFsWriteTextFile:
		return c.onWriteTextFile(ctx, params)
	}
	return nil, acp.NewMethodNotFound(method)
}

func (c *Conn) onUpdate(params json.RawMessage) {
	var n struct {
		SessionID string          `json:"sessionId"`
		Update    json.RawMessage `json:"update"`
	}
	if err := json.Unmarshal(params, &n); err != nil || len(n.Update) == 0 || string(n.Update) == "null" {
		c.log.Warn("忽略无法解析的 session/update", "err", err)
		return
	}
	c.mu.Lock()
	suppressed := c.suppress[n.SessionID] > 0
	c.mu.Unlock()
	if suppressed {
		return // load 回放的历史，不写入事件
	}
	u, chunk, err := parseUpdate(n.Update)
	if err != nil {
		c.log.Warn("忽略无法解析的 update", "session", n.SessionID, "err", err)
		return
	}
	if u.Kind == UpdateToolCall || u.Kind == UpdateToolCallUpdate {
		c.tracker(n.SessionID).observe(n.Update)
	}
	c.merge.add(n.SessionID, u, chunk)
}

func (c *Conn) tracker(sessionID string) *toolTracker {
	c.mu.Lock()
	defer c.mu.Unlock()
	t := c.tools[sessionID]
	if t == nil {
		t = newToolTracker()
		c.tools[sessionID] = t
	}
	return t
}

func (c *Conn) onPermission(ctx context.Context, params json.RawMessage) (any, *acp.RequestError) {
	var p struct {
		SessionID string             `json:"sessionId"`
		ToolCall  json.RawMessage    `json:"toolCall"`
		Options   []PermissionOption `json:"options"`
	}
	if err := json.Unmarshal(params, &p); err != nil || p.SessionID == "" {
		return nil, acp.NewInvalidParams(map[string]any{"error": "invalid session/request_permission params"})
	}
	// 审批请求之前的片段先送出，事件顺序和执行器发出的顺序一致。
	c.merge.flush(p.SessionID)
	req := c.tracker(p.SessionID).complete(p.SessionID, p.ToolCall)
	req.Options = p.Options
	if req.Options == nil {
		req.Options = []PermissionOption{}
	}
	out, err := c.h.RequestPermission(ctx, req)
	if err != nil {
		return nil, toRequestError(err)
	}
	if out.Cancelled || out.OptionID == "" {
		return permissionResponse{Outcome: permissionOutcome{Outcome: "cancelled"}}, nil
	}
	return permissionResponse{Outcome: permissionOutcome{Outcome: "selected", OptionID: out.OptionID}}, nil
}

type permissionResponse struct {
	Outcome permissionOutcome `json:"outcome"`
}

type permissionOutcome struct {
	Outcome  string `json:"outcome"`
	OptionID string `json:"optionId,omitempty"`
}

func (c *Conn) onReadTextFile(ctx context.Context, params json.RawMessage) (any, *acp.RequestError) {
	var p struct {
		SessionID string `json:"sessionId"`
		Path      string `json:"path"`
		Line      *int   `json:"line"`
		Limit     *int   `json:"limit"`
	}
	if err := json.Unmarshal(params, &p); err != nil || p.SessionID == "" || p.Path == "" {
		return nil, acp.NewInvalidParams(map[string]any{"error": "invalid fs/read_text_file params"})
	}
	c.merge.flush(p.SessionID)
	req := ReadRequest{SessionID: p.SessionID, Path: p.Path}
	if p.Line != nil {
		req.Line = *p.Line
	}
	if p.Limit != nil {
		req.Limit = *p.Limit
	}
	content, err := c.h.ReadTextFile(ctx, req)
	if err != nil {
		return nil, toRequestError(err)
	}
	return struct {
		Content string `json:"content"`
	}{content}, nil
}

func (c *Conn) onWriteTextFile(ctx context.Context, params json.RawMessage) (any, *acp.RequestError) {
	var p struct {
		SessionID string  `json:"sessionId"`
		Path      string  `json:"path"`
		Content   *string `json:"content"`
	}
	if err := json.Unmarshal(params, &p); err != nil || p.SessionID == "" || p.Path == "" || p.Content == nil {
		return nil, acp.NewInvalidParams(map[string]any{"error": "invalid fs/write_text_file params"})
	}
	c.merge.flush(p.SessionID)
	if err := c.h.WriteTextFile(ctx, WriteRequest{SessionID: p.SessionID, Path: p.Path, Content: *p.Content}); err != nil {
		return nil, toRequestError(err)
	}
	return struct{}{}, nil
}

// toRequestError 把处理器的错误转换为 JSON-RPC 错误：*Error 按其中的错误码，其他错误为 -32603。
func toRequestError(err error) *acp.RequestError {
	var e *Error
	if errors.As(err, &e) {
		var data any
		if len(e.Data) > 0 {
			data = e.Data
		}
		return acp.NewRequestError(e.Code, e.Message, data)
	}
	if errors.Is(err, context.Canceled) {
		return acp.NewRequestCancelled(nil)
	}
	return acp.NewInternalError(map[string]any{"details": err.Error()})
}

// toolTracker 记住每个工具调用最近一次给出的 kind、title、locations、rawInput，
// 用来补齐审批请求里没有给出的字段。
// 通知和审批请求在不同的协程里处理，所以要加锁。
type toolTracker struct {
	mu    sync.Mutex
	calls map[string]map[string]json.RawMessage
	order []string
}

// maxTrackedTools 是每个会话记住的工具调用数，超出时忘掉最早的。
const maxTrackedTools = 256

var trackedFields = []string{"kind", "title", "locations", "rawInput"}

func newToolTracker() *toolTracker {
	return &toolTracker{calls: map[string]map[string]json.RawMessage{}}
}

func (t *toolTracker) observe(update json.RawMessage) {
	var fields map[string]json.RawMessage
	if json.Unmarshal(update, &fields) != nil {
		return
	}
	var id string
	if json.Unmarshal(fields["toolCallId"], &id) != nil || id == "" {
		return
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	known := t.calls[id]
	if known == nil {
		known = map[string]json.RawMessage{}
		t.calls[id] = known
		t.order = append(t.order, id)
		if len(t.order) > maxTrackedTools {
			delete(t.calls, t.order[0])
			t.order = t.order[1:]
		}
	}
	for _, k := range trackedFields {
		if v, ok := fields[k]; ok && string(v) != "null" {
			known[k] = v
		}
	}
}

// complete 用记住的字段补齐 toolCall，解析出 kind、title 和路径。
func (t *toolTracker) complete(sessionID string, toolCall json.RawMessage) PermissionRequest {
	req := PermissionRequest{SessionID: sessionID, Locations: []string{}}
	fields := map[string]json.RawMessage{}
	if len(toolCall) > 0 {
		json.Unmarshal(toolCall, &fields)
	}
	if fields == nil {
		fields = map[string]json.RawMessage{}
	}
	json.Unmarshal(fields["toolCallId"], &req.ToolCallID)
	known := map[string]json.RawMessage{}
	t.mu.Lock()
	for k, v := range t.calls[req.ToolCallID] {
		known[k] = v
	}
	t.mu.Unlock()
	if len(known) > 0 {
		for _, k := range trackedFields {
			if v, ok := fields[k]; !ok || string(v) == "null" {
				if kv, ok := known[k]; ok {
					fields[k] = kv
				}
			}
		}
	}
	json.Unmarshal(fields["kind"], &req.Kind)
	json.Unmarshal(fields["title"], &req.Title)
	var locs []struct {
		Path string `json:"path"`
	}
	if json.Unmarshal(fields["locations"], &locs) == nil {
		for _, l := range locs {
			req.Locations = append(req.Locations, l.Path)
		}
	}
	req.ToolCall, _ = json.Marshal(fields)
	return req
}
