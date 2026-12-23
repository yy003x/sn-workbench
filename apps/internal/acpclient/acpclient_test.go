package acpclient

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"

	acp "github.com/coder/acp-go-sdk"
)

// fakeAgent 是进程内的 ACP agent：记录收到的消息，按方法名调用测试给出的处理函数。
type fakeAgent struct {
	conn *acp.Connection

	mu       sync.Mutex
	calls    []fakeCall
	handlers map[string]func(ctx context.Context, params json.RawMessage) (any, *acp.RequestError)
	out      io.Closer
}

type fakeCall struct {
	method string
	params json.RawMessage
}

func (a *fakeAgent) handle(ctx context.Context, method string, params json.RawMessage) (any, *acp.RequestError) {
	a.mu.Lock()
	a.calls = append(a.calls, fakeCall{method, append(json.RawMessage(nil), params...)})
	h := a.handlers[method]
	a.mu.Unlock()
	if h == nil {
		return nil, acp.NewMethodNotFound(method)
	}
	return h(ctx, params)
}

func (a *fakeAgent) on(method string, h func(ctx context.Context, params json.RawMessage) (any, *acp.RequestError)) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.handlers[method] = h
}

// paramsOf 返回某个方法最近一次收到的参数。
func (a *fakeAgent) paramsOf(t *testing.T, method string) json.RawMessage {
	t.Helper()
	a.mu.Lock()
	defer a.mu.Unlock()
	for i := len(a.calls) - 1; i >= 0; i-- {
		if a.calls[i].method == method {
			return a.calls[i].params
		}
	}
	t.Fatalf("agent 没有收到 %s", method)
	return nil
}

func (a *fakeAgent) count(method string) int {
	a.mu.Lock()
	defer a.mu.Unlock()
	n := 0
	for _, c := range a.calls {
		if c.method == method {
			n++
		}
	}
	return n
}

// update 发一条 session/update 通知。
func (a *fakeAgent) update(t *testing.T, sessionID string, update any) {
	t.Helper()
	if err := a.conn.SendNotification(context.Background(), "session/update", map[string]any{"sessionId": sessionID, "update": update}); err != nil {
		t.Errorf("发 update 失败：%v", err)
	}
}

func chunk(kind, text string) map[string]any {
	return map[string]any{"sessionUpdate": kind, "content": map[string]any{"type": "text", "text": text}}
}

// recorder 是测试用的 Handler。
type recorder struct {
	mu      sync.Mutex
	updates []Update
	perm    func(PermissionRequest) (PermissionOutcome, error)
	read    func(ReadRequest) (string, error)
	write   func(WriteRequest) error
}

func (r *recorder) Update(_ string, u Update) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.updates = append(r.updates, u)
}

func (r *recorder) RequestPermission(_ context.Context, req PermissionRequest) (PermissionOutcome, error) {
	return r.perm(req)
}

func (r *recorder) ReadTextFile(_ context.Context, req ReadRequest) (string, error) {
	return r.read(req)
}

func (r *recorder) WriteTextFile(_ context.Context, req WriteRequest) error { return r.write(req) }

func (r *recorder) all() []Update {
	r.mu.Lock()
	defer r.mu.Unlock()
	return append([]Update(nil), r.updates...)
}

// pair 建立客户端和假 agent 之间的连接。
func pair(t *testing.T, h Handler) (*Conn, *fakeAgent) {
	t.Helper()
	return pairWindow(t, h, 0)
}

func pairWindow(t *testing.T, h Handler, window time.Duration) (*Conn, *fakeAgent) {
	t.Helper()
	toAgentR, toAgentW := io.Pipe()
	toClientR, toClientW := io.Pipe()
	agent := &fakeAgent{handlers: map[string]func(context.Context, json.RawMessage) (any, *acp.RequestError){}, out: toClientW}
	agent.conn = acp.NewConnection(agent.handle, toClientW, toAgentR)
	agent.conn.SetLogger(discard())
	client := New(toAgentW, toClientR, Options{Handler: h, ClientVersion: "1.2.3", Logger: discard(), MergeWindow: window})
	t.Cleanup(func() {
		toAgentW.Close()
		toClientW.Close()
	})
	return client, agent
}

func ctxT(t *testing.T) context.Context {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	t.Cleanup(cancel)
	return ctx
}

func TestACPHandshakeAndConfig(t *testing.T) {
	c, agent := pair(t, &recorder{})
	agent.on("initialize", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		return json.RawMessage(`{"protocolVersion":1,"agentCapabilities":{"loadSession":true,
			"promptCapabilities":{"image":true,"embeddedContext":true},
			"sessionCapabilities":{"resume":{},"close":{},"list":null}},
			"agentInfo":{"name":"fake","version":"9"},"authMethods":[{"id":"login","name":"Login"}]}`), nil
	})
	agent.on("session/new", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		return json.RawMessage(`{"sessionId":"s1",
			"modes":{"currentModeId":"default","availableModes":[{"id":"default","name":"Default"},{"id":"plan","name":"Plan","description":"Read only"}]},
			"configOptions":[
			 {"type":"select","id":"model","name":"Model","category":"model","currentValue":"small",
			  "options":[{"group":"g1","name":"Group","options":[{"value":"small","name":"Small"},{"value":"large","name":"Large","description":"big"}]}]},
			 {"type":"select","id":"effort","name":"Effort","category":"thought_level","currentValue":"low","options":[{"value":"low","name":"Low"},{"value":"high","name":"High"}]},
			 {"type":"boolean","id":"fast","name":"Fast","currentValue":true},
			 {"type":"slider","id":"future","name":"Future","currentValue":3}
			]}`), nil
	})
	agent.on("session/set_mode", func(context.Context, json.RawMessage) (any, *acp.RequestError) { return struct{}{}, nil })
	agent.on("session/set_config_option", func(_ context.Context, p json.RawMessage) (any, *acp.RequestError) {
		if strings.Contains(string(p), `"bogus"`) {
			return nil, acp.NewInvalidParams(map[string]any{"allowed": []string{"small", "large"}})
		}
		return json.RawMessage(`{"configOptions":[{"type":"select","id":"model","name":"Model","category":"model","currentValue":"large","options":[{"value":"small","name":"Small"},{"value":"large","name":"Large"}]}]}`), nil
	})

	ctx := ctxT(t)
	init, err := c.Initialize(ctx)
	if err != nil {
		t.Fatal(err)
	}
	want := Capabilities{LoadSession: true, ResumeSession: true, CloseSession: true, Prompt: PromptCaps{Image: true, EmbeddedContext: true}}
	if init.Capabilities != want || init.AgentName != "fake" || init.ProtocolVersion != 1 || len(init.AuthMethods) != 1 {
		t.Errorf("initialize = %+v", init)
	}
	var ip map[string]any
	json.Unmarshal(agent.paramsOf(t, "initialize"), &ip)
	caps, _ := json.Marshal(ip["clientCapabilities"])
	info, _ := json.Marshal(ip["clientInfo"])
	if ip["protocolVersion"] != float64(1) || string(caps) != `{"fs":{"readTextFile":true,"writeTextFile":true},"terminal":false}` ||
		string(info) != `{"name":"sn-workbench","version":"1.2.3"}` {
		t.Errorf("initialize 参数 = %s", agent.paramsOf(t, "initialize"))
	}

	setup, err := c.NewSession(ctx, "/work/space", nil)
	if err != nil {
		t.Fatal(err)
	}
	if got := string(agent.paramsOf(t, "session/new")); got != `{"cwd":"/work/space","mcpServers":[]}` {
		t.Errorf("session/new 参数 = %s", got)
	}
	if setup.SessionID != "s1" || setup.Modes == nil || setup.Modes.CurrentModeID != "default" || len(setup.Modes.Available) != 2 ||
		setup.Modes.Available[1].Description != "Read only" {
		t.Errorf("setup = %+v", setup)
	}
	if len(setup.ConfigOptions) != 4 {
		t.Fatalf("configOptions = %+v", setup.ConfigOptions)
	}
	model, ok := FindCategory(setup.ConfigOptions, CategoryModel)
	if !ok || model.CurrentValue != "small" || strings.Join(model.Values(), ",") != "small,large" || model.Options[1].Description != "big" {
		t.Errorf("model = %+v（分组应展开）", model)
	}
	if effort, ok := FindCategory(setup.ConfigOptions, CategoryThoughtLevel); !ok || effort.ID != "effort" {
		t.Errorf("thought_level = %+v", effort)
	}
	if fast := setup.ConfigOptions[2]; fast.Type != "boolean" || fast.CurrentValue != "true" {
		t.Errorf("布尔配置项 = %+v", fast)
	}

	if err := c.SetMode(ctx, "s1", "plan"); err != nil {
		t.Fatal(err)
	}
	if got := string(agent.paramsOf(t, "session/set_mode")); got != `{"sessionId":"s1","modeId":"plan"}` {
		t.Errorf("set_mode 参数 = %s", got)
	}
	opts, err := c.SetConfigOption(ctx, "s1", "model", "large")
	if err != nil || len(opts) != 1 || opts[0].CurrentValue != "large" {
		t.Errorf("set_config_option = %+v %v", opts, err)
	}
	if got := string(agent.paramsOf(t, "session/set_config_option")); got != `{"sessionId":"s1","configId":"model","value":"large"}` {
		t.Errorf("set_config_option 参数 = %s", got)
	}
	if _, err := c.SetConfigOption(ctx, "s1", "fast", false); err != nil {
		t.Fatal(err)
	}
	if got := string(agent.paramsOf(t, "session/set_config_option")); got != `{"sessionId":"s1","configId":"fast","type":"boolean","value":false}` {
		t.Errorf("布尔 set_config_option 参数 = %s", got)
	}
	_, err = c.SetConfigOption(ctx, "s1", "model", "bogus")
	var e *Error
	if !errors.As(err, &e) || e.Code != CodeInvalidParams || !strings.Contains(e.Error(), "allowed") {
		t.Errorf("被拒绝的配置 = %v", err)
	}
}

func TestACPAuthRequiredAndUnsupported(t *testing.T) {
	c, agent := pair(t, &recorder{})
	agent.on("session/new", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		return nil, acp.NewAuthRequired(nil)
	})
	ctx := ctxT(t)
	if _, err := c.NewSession(ctx, "/w", nil); !IsAuthRequired(err) {
		t.Errorf("session/new = %v，应为需要认证", err)
	}
	if _, err := c.ResumeSession(ctx, "s1", "/w", nil); !IsMethodNotFound(err) {
		t.Errorf("未实现的 resume = %v，应为 -32601", err)
	}
}

// TestUpdatesMerged：50 毫秒内连续的片段合并成一条，其他 update 原样送出且保持顺序；prompt 返回前全部送达。
func TestACPUpdatesMerged(t *testing.T) {
	rec := &recorder{}
	// 窗口放宽到 300 毫秒，避免机器慢时一组片段被拆开；窗口本身的默认值另有断言。
	c, agent := pairWindow(t, rec, 300*time.Millisecond)
	if DefaultMergeWindow != 50*time.Millisecond || newMerger(0, nil).window != DefaultMergeWindow {
		t.Errorf("默认合并窗口应为 50 毫秒")
	}
	agent.on("session/prompt", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		for i := range 10 {
			agent.update(t, "s1", chunk(UpdateAgentMessageChunk, string(rune('a'+i))))
		}
		agent.update(t, "s1", map[string]any{"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "Read", "kind": "read"})
		agent.update(t, "s1", chunk(UpdateAgentThoughtChunk, "th"))
		agent.update(t, "s1", chunk(UpdateAgentThoughtChunk, "ink"))
		agent.update(t, "s1", chunk(UpdateAgentMessageChunk, "X"))
		time.Sleep(700 * time.Millisecond) // 窗口过去：下一个片段另起一条
		agent.update(t, "s1", chunk(UpdateAgentMessageChunk, "Y"))
		agent.update(t, "s1", map[string]any{"sessionUpdate": "agent_message_chunk",
			"content": map[string]any{"type": "text", "text": "Z", "annotations": map[string]any{"priority": 1}}})
		agent.update(t, "s1", chunk(UpdateAgentMessageChunk, "W"))
		return json.RawMessage(`{"stopReason":"end_turn","usage":{"inputTokens":3,"outputTokens":4,"totalTokens":7}}`), nil
	})
	res, err := c.Prompt(ctxT(t), "s1", "hi")
	if err != nil {
		t.Fatal(err)
	}
	if res.StopReason != StopEndTurn || string(res.Usage) != `{"inputTokens":3,"outputTokens":4,"totalTokens":7}` {
		t.Errorf("prompt = %+v %s", res, res.Usage)
	}
	var got []string
	for _, u := range rec.all() {
		got = append(got, u.Kind+":"+u.Text)
	}
	want := []string{
		"agent_message_chunk:abcdefghij",
		"tool_call:",
		"agent_thought_chunk:think",
		"agent_message_chunk:X",
		"agent_message_chunk:Y",
		"agent_message_chunk:Z", // 带 annotations，不合并
		"agent_message_chunk:W",
	}
	if strings.Join(got, "|") != strings.Join(want, "|") {
		t.Errorf("update 顺序 = %v\n应为 %v", got, want)
	}
	all := rec.all()
	if string(all[0].Raw) != `{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"abcdefghij"}}` {
		t.Errorf("合并后的 update = %s", all[0].Raw)
	}
	if !strings.Contains(string(all[5].Raw), "annotations") {
		t.Errorf("不能合并的片段应原样送出：%s", all[5].Raw)
	}
	var single map[string]any
	if json.Unmarshal(all[3].Raw, &single) != nil || single["sessionUpdate"] != "agent_message_chunk" {
		t.Errorf("单个片段应原样送出：%s", all[3].Raw)
	}
}

// TestPermissionForwarding：审批请求交给 Handler，缺少的字段用之前的 tool_call 补齐；回复按 ACP 编码。
func TestACPPermissionForwarding(t *testing.T) {
	var got []PermissionRequest
	var mu sync.Mutex
	rec := &recorder{perm: func(req PermissionRequest) (PermissionOutcome, error) {
		mu.Lock()
		got = append(got, req)
		n := len(got)
		mu.Unlock()
		if n == 1 {
			return PermissionOutcome{OptionID: "allow"}, nil
		}
		return PermissionOutcome{Cancelled: true}, nil
	}}
	c, agent := pair(t, rec)
	var outcomes []string
	agent.on("session/prompt", func(ctx context.Context, _ json.RawMessage) (any, *acp.RequestError) {
		agent.update(t, "s1", chunk(UpdateAgentMessageChunk, "before"))
		agent.update(t, "s1", map[string]any{"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "Edit a.txt",
			"kind": "edit", "status": "pending", "locations": []any{map[string]any{"path": "/w/a.txt"}}, "rawInput": map[string]any{"x": 1}})
		for range 2 {
			res, err := acp.SendRequest[json.RawMessage](agent.conn, ctx, "session/request_permission", map[string]any{
				"sessionId": "s1",
				"toolCall":  map[string]any{"toolCallId": "t1", "status": "pending"},
				"options": []any{
					map[string]any{"optionId": "allow", "name": "Allow", "kind": "allow_once"},
					map[string]any{"optionId": "deny", "name": "Deny", "kind": "reject_once"},
				},
			})
			if err != nil {
				t.Errorf("审批请求失败：%v", err)
			}
			outcomes = append(outcomes, string(res))
		}
		return json.RawMessage(`{"stopReason":"end_turn"}`), nil
	})
	if _, err := c.Prompt(ctxT(t), "s1", "go"); err != nil {
		t.Fatal(err)
	}
	if len(got) != 2 {
		t.Fatalf("Handler 收到 %d 个审批请求", len(got))
	}
	req := got[0]
	if req.SessionID != "s1" || req.ToolCallID != "t1" || req.Kind != "edit" || req.Title != "Edit a.txt" ||
		len(req.Locations) != 1 || req.Locations[0] != "/w/a.txt" || len(req.Options) != 2 || req.Options[1].Kind != "reject_once" {
		t.Errorf("审批请求 = %+v", req)
	}
	var tc map[string]any
	json.Unmarshal(req.ToolCall, &tc)
	if tc["kind"] != "edit" || tc["status"] != "pending" || tc["rawInput"] == nil {
		t.Errorf("补齐后的 toolCall = %s", req.ToolCall)
	}
	if outcomes[0] != `{"outcome":{"outcome":"selected","optionId":"allow"}}` || outcomes[1] != `{"outcome":{"outcome":"cancelled"}}` {
		t.Errorf("回复 = %v", outcomes)
	}
	// 审批请求之前的片段在审批之前送出。
	if us := rec.all(); len(us) < 2 || us[0].Text != "before" {
		t.Errorf("update = %+v", us)
	}
}

func TestACPFileSystemForwarding(t *testing.T) {
	var reads []ReadRequest
	var writes []WriteRequest
	rec := &recorder{
		read: func(req ReadRequest) (string, error) {
			reads = append(reads, req)
			if strings.HasSuffix(req.Path, "missing") {
				return "", &Error{Code: CodeResourceNotFound, Message: "Resource not found"}
			}
			return "content", nil
		},
		write: func(req WriteRequest) error {
			writes = append(writes, req)
			if strings.HasPrefix(req.Path, "/outside") {
				return &Error{Code: CodeInvalidParams, Message: "path is outside the workspace"}
			}
			if strings.HasPrefix(req.Path, "/boom") {
				return errors.New("disk full")
			}
			return nil
		},
	}
	c, agent := pair(t, rec)
	type result struct {
		res json.RawMessage
		err error
	}
	var results []result
	agent.on("session/prompt", func(ctx context.Context, _ json.RawMessage) (any, *acp.RequestError) {
		calls := []struct {
			method string
			params map[string]any
		}{
			{"fs/read_text_file", map[string]any{"sessionId": "s1", "path": "/w/a.txt", "line": 2, "limit": 3}},
			{"fs/read_text_file", map[string]any{"sessionId": "s1", "path": "/w/missing", "line": nil}},
			{"fs/write_text_file", map[string]any{"sessionId": "s1", "path": "/w/b.txt", "content": "hello"}},
			{"fs/write_text_file", map[string]any{"sessionId": "s1", "path": "/outside/b.txt", "content": ""}},
			{"fs/write_text_file", map[string]any{"sessionId": "s1", "path": "/boom", "content": "x"}},
			{"terminal/create", map[string]any{"sessionId": "s1", "command": "ls"}},
		}
		for _, call := range calls {
			res, err := acp.SendRequest[json.RawMessage](agent.conn, ctx, call.method, call.params)
			results = append(results, result{res, err})
		}
		return json.RawMessage(`{"stopReason":"end_turn"}`), nil
	})
	if _, err := c.Prompt(ctxT(t), "s1", "go"); err != nil {
		t.Fatal(err)
	}
	if string(results[0].res) != `{"content":"content"}` || reads[0] != (ReadRequest{SessionID: "s1", Path: "/w/a.txt", Line: 2, Limit: 3}) {
		t.Errorf("read = %s %+v", results[0].res, reads)
	}
	codeOf := func(err error) int {
		var re *acp.RequestError
		if errors.As(err, &re) {
			return re.Code
		}
		return 0
	}
	if codeOf(results[1].err) != CodeResourceNotFound || reads[1].Line != 0 {
		t.Errorf("读不存在的文件 = %v", results[1].err)
	}
	if string(results[2].res) != `{}` || writes[0].Content != "hello" {
		t.Errorf("write = %s %+v", results[2].res, writes)
	}
	if codeOf(results[3].err) != CodeInvalidParams || !strings.Contains(results[3].err.Error(), "outside") {
		t.Errorf("越界写入 = %v", results[3].err)
	}
	if codeOf(results[4].err) != CodeInternalError {
		t.Errorf("写入失败 = %v", results[4].err)
	}
	if codeOf(results[5].err) != CodeMethodNotFound {
		t.Errorf("终端 = %v，应为 -32601", results[5].err)
	}
}

func TestACPCancelAndClose(t *testing.T) {
	c, agent := pair(t, &recorder{})
	cancelled := make(chan struct{})
	agent.on("session/cancel", func(_ context.Context, p json.RawMessage) (any, *acp.RequestError) {
		if string(p) == `{"sessionId":"s1"}` {
			close(cancelled)
		}
		return nil, nil
	})
	agent.on("session/prompt", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		select {
		case <-cancelled:
			return json.RawMessage(`{"stopReason":"cancelled"}`), nil
		case <-time.After(5 * time.Second):
			return nil, acp.NewInternalError(nil)
		}
	})
	agent.on("session/close", func(context.Context, json.RawMessage) (any, *acp.RequestError) { return struct{}{}, nil })
	done := make(chan *PromptResult, 1)
	go func() {
		res, err := c.Prompt(context.Background(), "s1", "slow")
		if err != nil {
			t.Error(err)
		}
		done <- res
	}()
	time.Sleep(50 * time.Millisecond)
	if err := c.Cancel(ctxT(t), "s1"); err != nil {
		t.Fatal(err)
	}
	select {
	case res := <-done:
		if res == nil || res.StopReason != StopCancelled {
			t.Errorf("取消后的 prompt = %+v", res)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("取消后 prompt 没有结束")
	}
	if err := c.CloseSession(ctxT(t), "s1"); err != nil || agent.count("session/close") != 1 {
		t.Errorf("close = %v", err)
	}
}

// TestLoadSuppressesReplay：load 期间回放的 update 不交给 Handler；resume 的参数带空的 mcpServers。
func TestACPLoadSuppressesReplay(t *testing.T) {
	rec := &recorder{}
	c, agent := pair(t, rec)
	agent.on("session/load", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		for _, text := range []string{"old ", "history ", "replayed"} {
			agent.update(t, "s1", chunk(UpdateAgentMessageChunk, text))
		}
		agent.update(t, "s1", map[string]any{"sessionUpdate": "tool_call", "toolCallId": "old", "title": "Old", "kind": "read"})
		return json.RawMessage(`{"modes":{"currentModeId":"plan","availableModes":[]}}`), nil
	})
	agent.on("session/resume", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		return json.RawMessage(`{}`), nil
	})
	agent.on("session/prompt", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		agent.update(t, "s1", chunk(UpdateAgentMessageChunk, "fresh"))
		return json.RawMessage(`{"stopReason":"end_turn"}`), nil
	})
	ctx := ctxT(t)
	setup, err := c.LoadSession(ctx, "s1", "/w", nil)
	if err != nil || setup.SessionID != "s1" || setup.Modes.CurrentModeID != "plan" {
		t.Fatalf("load = %+v %v", setup, err)
	}
	if got := string(agent.paramsOf(t, "session/load")); got != `{"sessionId":"s1","cwd":"/w","mcpServers":[]}` {
		t.Errorf("session/load 参数 = %s", got)
	}
	if n := len(rec.all()); n != 0 {
		t.Errorf("load 回放的 %d 条 update 不应交给 Handler", n)
	}
	if _, err := c.Prompt(ctx, "s1", "next"); err != nil {
		t.Fatal(err)
	}
	if us := rec.all(); len(us) != 1 || us[0].Text != "fresh" {
		t.Errorf("load 之后的 update = %+v", us)
	}
	if _, err := c.ResumeSession(ctx, "s1", "/w", nil); err != nil {
		t.Fatal(err)
	}
	if got := string(agent.paramsOf(t, "session/resume")); got != `{"sessionId":"s1","cwd":"/w","mcpServers":[]}` {
		t.Errorf("session/resume 参数 = %s", got)
	}
}

func TestACPDisconnectDuringPrompt(t *testing.T) {
	rec := &recorder{}
	c, agent := pair(t, rec)
	agent.on("session/prompt", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		agent.update(t, "s1", chunk(UpdateAgentMessageChunk, "partial"))
		time.Sleep(20 * time.Millisecond)
		agent.out.Close() // 模拟进程退出：输出结束
		return nil, nil
	})
	_, err := c.Prompt(ctxT(t), "s1", "crash")
	if !errors.Is(err, ErrDisconnected) {
		t.Fatalf("断开后 prompt = %v，应为 ErrDisconnected", err)
	}
	select {
	case <-c.Done():
	case <-time.After(time.Second):
		t.Error("Done 没有关闭")
	}
	if us := rec.all(); len(us) != 1 || us[0].Text != "partial" {
		t.Errorf("断开前的片段应送达：%+v", us)
	}
}

func TestACPProbe(t *testing.T) {
	for _, closeCap := range []bool{true, false} {
		c, agent := pair(t, RejectingHandler{})
		caps := `{}`
		if closeCap {
			caps = `{"close":{}}`
		}
		agent.on("initialize", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
			return json.RawMessage(`{"protocolVersion":1,"agentCapabilities":{"sessionCapabilities":` + caps + `},"authMethods":[]}`), nil
		})
		agent.on("session/new", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
			return json.RawMessage(`{"sessionId":"p1","configOptions":[{"type":"select","id":"model","name":"Model","category":"model","currentValue":"m","options":[{"value":"m","name":"M"}]}]}`), nil
		})
		agent.on("session/close", func(context.Context, json.RawMessage) (any, *acp.RequestError) { return struct{}{}, nil })
		res, err := c.Probe(ctxT(t), "/probe", nil)
		if err != nil || res.Modes != nil || len(res.ConfigOptions) != 1 || res.Initialize.Capabilities.CloseSession != closeCap {
			t.Fatalf("probe = %+v %v", res, err)
		}
		want := 0
		if closeCap {
			want = 1
		}
		if n := agent.count("session/close"); n != want {
			t.Errorf("close 能力 %v 时 session/close 调用了 %d 次", closeCap, n)
		}
	}
}

func discard() *slog.Logger { return slog.New(slog.DiscardHandler) }

// session/new、session/resume、session/load 带上注册表的 session_meta（作为 _meta）；为空时不发送 _meta。
func TestACPSessionMeta(t *testing.T) {
	c, agent := pair(t, &recorder{})
	ctx := ctxT(t)
	setup := func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		return map[string]any{"sessionId": "s1"}, nil
	}
	for _, m := range []string{"session/new", "session/resume", "session/load"} {
		agent.on(m, setup)
	}
	meta := Meta{"claudeCode": map[string]any{"options": map[string]any{"allowDangerouslySkipPermissions": false}}}
	wantMeta := `{"claudeCode":{"options":{"allowDangerouslySkipPermissions":false}}}`
	if _, err := c.NewSession(ctx, "/w", meta); err != nil {
		t.Fatal(err)
	}
	if _, err := c.ResumeSession(ctx, "s1", "/w", meta); err != nil {
		t.Fatal(err)
	}
	if _, err := c.LoadSession(ctx, "s1", "/w", meta); err != nil {
		t.Fatal(err)
	}
	for _, m := range []string{"session/new", "session/resume", "session/load"} {
		var p struct {
			Meta       json.RawMessage `json:"_meta"`
			McpServers json.RawMessage `json:"mcpServers"`
		}
		json.Unmarshal(agent.paramsOf(t, m), &p)
		if string(p.Meta) != wantMeta || string(p.McpServers) != "[]" {
			t.Errorf("%s 的参数 = %s", m, agent.paramsOf(t, m))
		}
	}
	for _, empty := range []Meta{nil, {}} {
		if _, err := c.NewSession(ctx, "/w", empty); err != nil {
			t.Fatal(err)
		}
		if strings.Contains(string(agent.paramsOf(t, "session/new")), "_meta") {
			t.Errorf("session_meta 为空时不应发送 _meta：%s", agent.paramsOf(t, "session/new"))
		}
	}
}

// 不认识的通知（例如 auth/status_update）被忽略；不认识的请求回复 -32601；连接照常工作。
func TestACPUnknownMessages(t *testing.T) {
	rec := &recorder{}
	c, agent := pair(t, rec)
	ctx := ctxT(t)
	if err := agent.conn.SendNotification(ctx, "auth/status_update", map[string]any{"status": "authenticated"}); err != nil {
		t.Fatal(err)
	}
	_, err := acp.SendRequest[json.RawMessage](agent.conn, ctx, "terminal/create", map[string]any{"sessionId": "s1", "command": "ls"})
	var reqErr *acp.RequestError
	if !errors.As(err, &reqErr) || reqErr.Code != CodeMethodNotFound {
		t.Fatalf("不认识的请求应回复 -32601，得到 %v", err)
	}
	_, err = acp.SendRequest[json.RawMessage](agent.conn, ctx, "_vendor/whatever", map[string]any{})
	if !errors.As(err, &reqErr) || reqErr.Code != CodeMethodNotFound {
		t.Fatalf("不认识的扩展请求应回复 -32601，得到 %v", err)
	}
	agent.on("session/new", func(context.Context, json.RawMessage) (any, *acp.RequestError) {
		return map[string]any{"sessionId": "s1"}, nil
	})
	if _, err := c.NewSession(ctx, "/w", nil); err != nil {
		t.Fatalf("忽略未知消息后连接应照常工作：%v", err)
	}
	if n := len(rec.all()); n != 0 {
		t.Errorf("未知通知不应变成 update：%+v", rec.all())
	}
}
