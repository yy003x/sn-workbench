//go:build unix

package session_test

// 这里是一个极小的假执行器：测试二进制在 SNW_FAKE_AGENT=1 时不跑测试，而是按行读写 JSON-RPC（NDJSON），
// 用来复现 mock 不好复现的真实执行器行为（T5 实测）：
//   - 配置项的 id 和 category 不同（model_choice / reasoning_effort），只能按 category 找；
//   - 拒绝选项的 optionId 是 cancel（kind 为 reject_once）；
//   - 审批被拒绝后自己以 cancelled 结束轮次；没有取消也会以 cancelled 结束；
//   - 发 auth/status_update 之类客户端不认识的通知，以及不认识的请求。
// 收到的每个请求和通知、以及客户端对它的请求的回复，都追加写到 SNW_FAKE_LOG。

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"go.yaml.in/yaml/v3"

	"sn-workbench/apps/internal/testutil"
)

func TestMain(m *testing.M) {
	if os.Getenv("SNW_FAKE_AGENT") == "1" {
		os.Exit(runFakeAgent(os.Stdin, os.Stdout))
	}
	os.Exit(testutil.RunMain(m))
}

type rpcMessage struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id,omitempty"`
	Method  string          `json:"method,omitempty"`
	Params  json.RawMessage `json:"params,omitempty"`
	Result  json.RawMessage `json:"result,omitempty"`
	Error   *rpcError       `json:"error,omitempty"`
}

type rpcError struct {
	Code    int             `json:"code"`
	Message string          `json:"message"`
	Data    json.RawMessage `json:"data,omitempty"`
}

type fakeAgent struct {
	outMu sync.Mutex
	out   io.Writer
	logMu sync.Mutex
	log   *os.File

	mu       sync.Mutex
	nextID   int
	waiting  map[string]chan rpcMessage
	cwd      map[string]string
	cancels  map[string]chan struct{}
	noResume bool
}

func runFakeAgent(in io.Reader, out io.Writer) int {
	a := &fakeAgent{
		out: out, waiting: map[string]chan rpcMessage{}, cwd: map[string]string{}, cancels: map[string]chan struct{}{},
		noResume: os.Getenv("SNW_FAKE_NO_RESUME") == "1",
	}
	if p := os.Getenv("SNW_FAKE_LOG"); p != "" {
		f, err := os.OpenFile(p, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o600)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			return 1
		}
		a.log = f
	}
	sc := bufio.NewScanner(in)
	sc.Buffer(make([]byte, 0, 64<<10), 16<<20)
	for sc.Scan() {
		var m rpcMessage
		if err := json.Unmarshal(sc.Bytes(), &m); err != nil {
			continue
		}
		switch {
		case m.Method != "" && m.ID != nil:
			go a.request(m)
		case m.Method != "":
			a.record("in", m.Method, m.Params, nil)
			a.notification(m)
		case m.ID != nil:
			a.mu.Lock()
			ch := a.waiting[string(m.ID)]
			delete(a.waiting, string(m.ID))
			a.mu.Unlock()
			if ch != nil {
				ch <- m
			}
		}
	}
	return 0
}

func (a *fakeAgent) record(dir, method string, params json.RawMessage, reply *rpcMessage) {
	if a.log == nil {
		return
	}
	rec := map[string]any{"agent": os.Getenv("SNW_FAKE_NAME"), "dir": dir, "method": method, "params": params}
	if reply != nil {
		rec["result"], rec["error"] = reply.Result, reply.Error
	}
	data, _ := json.Marshal(rec)
	a.logMu.Lock()
	a.log.Write(append(data, '\n'))
	a.logMu.Unlock()
}

func (a *fakeAgent) send(m rpcMessage) {
	m.JSONRPC = "2.0"
	data, _ := json.Marshal(m)
	a.outMu.Lock()
	a.out.Write(append(data, '\n'))
	a.outMu.Unlock()
}

func (a *fakeAgent) reply(id json.RawMessage, result any) {
	data, _ := json.Marshal(result)
	a.send(rpcMessage{ID: id, Result: data})
}

func (a *fakeAgent) fail(id json.RawMessage, code int, msg string) {
	a.send(rpcMessage{ID: id, Error: &rpcError{Code: code, Message: msg}})
}

func (a *fakeAgent) notify(method string, params any) {
	data, _ := json.Marshal(params)
	a.send(rpcMessage{Method: method, Params: data})
}

// call 向客户端发请求并等回复。
func (a *fakeAgent) call(method string, params any) rpcMessage {
	a.mu.Lock()
	a.nextID++
	id := json.RawMessage(strconv.Itoa(a.nextID))
	ch := make(chan rpcMessage, 1)
	a.waiting[string(id)] = ch
	a.mu.Unlock()
	data, _ := json.Marshal(params)
	a.send(rpcMessage{ID: id, Method: method, Params: data})
	select {
	case m := <-ch:
		a.record("reply", method, data, &m)
		return m
	case <-time.After(60 * time.Second):
		return rpcMessage{Error: &rpcError{Code: -1, Message: "timeout"}}
	}
}

func (a *fakeAgent) update(sessionID string, update map[string]any) {
	a.notify("session/update", map[string]any{"sessionId": sessionID, "update": update})
}

func (a *fakeAgent) text(sessionID, text string) {
	a.update(sessionID, map[string]any{"sessionUpdate": "agent_message_chunk", "content": map[string]any{"type": "text", "text": text}})
}

// fakeConfigOptions 是假执行器在工作目录 cwd 下的配置项：id 和 category 故意不同。
// 模型列表默认是 fast、smart。cwd 里有 .fake-models 时用它，否则用 SNW_FAKE_MODELS_FILE（存在时），每行一个取值：
// 用来模拟执行器的模型列表在服务运行期间变化，以及某个工作区的列表本来就和探测目录不同。
func fakeConfigOptions(cwd string) []map[string]any {
	opt := func(id, name, category, current string, values ...string) map[string]any {
		var vs []map[string]any
		for _, v := range values {
			vs = append(vs, map[string]any{"value": v, "name": strings.ToUpper(v)})
		}
		return map[string]any{"id": id, "name": name, "category": category, "type": "select", "currentValue": current, "options": vs}
	}
	models := []string{"fast", "smart"}
	if cwd != "" {
		if m := readFakeModels(filepath.Join(cwd, ".fake-models")); m != nil {
			models = m
		} else if m := readFakeModels(os.Getenv("SNW_FAKE_MODELS_FILE")); m != nil {
			models = m
		}
	}
	return []map[string]any{
		opt("model_choice", "Model", "model", "fast", models...),
		opt("reasoning_effort", "Effort", "thought_level", "low", "low", "high"),
		opt("mode", "Mode", "mode", "build", "plan", "build"),
	}
}

// readFakeModels 读模型列表文件（每行一个取值）；文件不存在或为空时返回 nil。
func readFakeModels(path string) []string {
	if path == "" {
		return nil
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	var out []string
	for line := range strings.SplitSeq(string(data), "\n") {
		if v := strings.TrimSpace(line); v != "" {
			out = append(out, v)
		}
	}
	return out
}

// fakeModelsFile 返回假执行器的全局模型列表文件（SNW_FAKE_MODELS_FILE），和日志在同一个目录。
func fakeModelsFile(log string) string { return filepath.Join(filepath.Dir(log), "models.txt") }

var fakeModes = map[string]any{
	"currentModeId": "auto",
	"availableModes": []map[string]any{
		{"id": "auto", "name": "Auto"}, {"id": "plan", "name": "Plan"}, {"id": "write", "name": "Write"},
	},
}

func (a *fakeAgent) request(m rpcMessage) {
	a.record("in", m.Method, m.Params, nil)
	var p struct {
		SessionID string `json:"sessionId"`
		Cwd       string `json:"cwd"`
		ConfigID  string `json:"configId"`
		Value     any    `json:"value"`
		Prompt    []struct {
			Text string `json:"text"`
		} `json:"prompt"`
	}
	json.Unmarshal(m.Params, &p)
	switch m.Method {
	case "initialize":
		caps := map[string]any{"close": map[string]any{}}
		if !a.noResume {
			caps["resume"] = map[string]any{}
		}
		a.reply(m.ID, map[string]any{
			"protocolVersion":   1,
			"agentCapabilities": map[string]any{"loadSession": true, "sessionCapabilities": caps},
			"agentInfo":         map[string]any{"name": "fake", "version": "0"},
			"authMethods":       []any{},
		})
		// 真实执行器（Claude、Codex）这样报告登录状态；客户端不认识，应忽略。
		a.notify("auth/status_update", map[string]any{"status": "authenticated"})
	case "session/new":
		a.mu.Lock()
		a.nextID++
		id := fmt.Sprintf("fake-%d-%d", os.Getpid(), a.nextID)
		a.cwd[id] = p.Cwd
		a.mu.Unlock()
		a.reply(m.ID, map[string]any{"sessionId": id, "modes": fakeModes, "configOptions": fakeConfigOptions(p.Cwd)})
	case "session/resume":
		a.mu.Lock()
		a.cwd[p.SessionID] = p.Cwd
		a.mu.Unlock()
		a.reply(m.ID, map[string]any{"modes": fakeModes, "configOptions": fakeConfigOptions(p.Cwd)})
	case "session/load":
		a.mu.Lock()
		a.cwd[p.SessionID] = p.Cwd
		a.mu.Unlock()
		a.update(p.SessionID, map[string]any{"sessionUpdate": "user_message_chunk", "content": map[string]any{"type": "text", "text": "replayed"}})
		a.text(p.SessionID, "replayed answer")
		a.reply(m.ID, map[string]any{"modes": fakeModes, "configOptions": fakeConfigOptions(p.Cwd)})
	case "session/set_mode", "session/close":
		a.reply(m.ID, map[string]any{})
	case "session/set_config_option":
		a.mu.Lock()
		cwd := a.cwd[p.SessionID]
		a.mu.Unlock()
		opts := fakeConfigOptions(cwd)
		for _, o := range opts {
			if o["id"] != p.ConfigID {
				continue
			}
			for _, v := range o["options"].([]map[string]any) {
				if v["value"] == p.Value {
					a.reply(m.ID, map[string]any{"configOptions": opts})
					return
				}
			}
		}
		a.fail(m.ID, -32602, fmt.Sprintf("invalid config %s=%v", p.ConfigID, p.Value))
	case "session/prompt":
		a.prompt(m.ID, p.SessionID, p.Prompt[0].Text)
	default:
		a.fail(m.ID, -32601, "method not found: "+m.Method)
	}
}

func (a *fakeAgent) notification(m rpcMessage) {
	if m.Method != "session/cancel" {
		return
	}
	var p struct {
		SessionID string `json:"sessionId"`
	}
	json.Unmarshal(m.Params, &p)
	a.mu.Lock()
	if ch := a.cancels[p.SessionID]; ch != nil {
		close(ch)
		delete(a.cancels, p.SessionID)
	}
	a.mu.Unlock()
}

func (a *fakeAgent) prompt(id json.RawMessage, sessionID, text string) {
	end := func(reason string) { a.reply(id, map[string]any{"stopReason": reason}) }
	switch text {
	case "reject-me":
		// 申请编辑工作区里的文件；被拒绝后像 Codex 一样以 cancelled 结束。
		a.mu.Lock()
		file := filepath.Join(a.cwd[sessionID], "f.txt")
		a.mu.Unlock()
		tool := map[string]any{"toolCallId": "t1", "title": "Edit f.txt", "kind": "edit", "status": "pending", "locations": []map[string]any{{"path": file}}}
		a.update(sessionID, map[string]any{"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "Edit f.txt", "kind": "edit", "status": "pending", "locations": []map[string]any{{"path": file}}})
		res := a.call("session/request_permission", map[string]any{
			"sessionId": sessionID,
			"toolCall":  tool,
			"options": []map[string]any{
				{"optionId": "approve", "name": "Approve", "kind": "allow_once"},
				{"optionId": "cancel", "name": "Cancel", "kind": "reject_once"},
			},
		})
		var out struct {
			Outcome struct {
				Outcome  string `json:"outcome"`
				OptionID string `json:"optionId"`
			} `json:"outcome"`
		}
		json.Unmarshal(res.Result, &out)
		if out.Outcome.Outcome == "selected" && out.Outcome.OptionID == "approve" {
			a.text(sessionID, "approved")
			end("end_turn")
			return
		}
		end("cancelled")
	case "give-up":
		end("cancelled")
	case "wait-cancel":
		ch := make(chan struct{})
		a.mu.Lock()
		a.cancels[sessionID] = ch
		a.mu.Unlock()
		a.text(sessionID, "waiting")
		select {
		case <-ch:
		case <-time.After(30 * time.Second):
		}
		end("cancelled")
	case "unknown-request":
		res := a.call("x/unknown", map[string]any{"sessionId": sessionID})
		if res.Error != nil {
			a.text(sessionID, fmt.Sprintf("error %d", res.Error.Code))
		} else {
			a.text(sessionID, "no error")
		}
		end("end_turn")
	default:
		a.text(sessionID, "fake: "+text)
		end("end_turn")
	}
}

// fakeRegistry 写一个只含假执行器的注册表：fake 支持 resume，fake-load 只支持 load（像 Pi）。
// 返回注册表路径和假执行器的日志路径。
func fakeRegistry(t *testing.T) (registry, log string) {
	t.Helper()
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	log = filepath.Join(dir, "fake.jsonl")
	models := fakeModelsFile(log)
	meta := map[string]any{"claudeCode": map[string]any{"options": map[string]any{"allowDangerouslySkipPermissions": false}}}
	modes := map[string]any{
		"read-only":       map[string]any{"config": map[string]any{"mode": "plan"}},                      // 没有 acp_mode
		"workspace-write": map[string]any{"acp_mode": "write"},                                           // 只有 acp_mode
		"ask":             map[string]any{"acp_mode": "auto", "config": map[string]any{"mode": "build"}}, // 两者都有
	}
	reg := map[string]any{"agents": []map[string]any{
		{
			"id": "fake", "name": "Fake", "command": exe, "isolation": "partial",
			"env":          map[string]any{"set": map[string]string{"SNW_FAKE_AGENT": "1", "SNW_FAKE_LOG": log, "SNW_FAKE_NAME": "fake", "SNW_FAKE_MODELS_FILE": models}},
			"session_meta": meta,
			"modes":        modes,
		},
		{
			"id": "fake-load", "name": "Fake (load only)", "command": exe, "isolation": "partial",
			"env":   map[string]any{"set": map[string]string{"SNW_FAKE_AGENT": "1", "SNW_FAKE_LOG": log, "SNW_FAKE_NAME": "fake-load", "SNW_FAKE_NO_RESUME": "1", "SNW_FAKE_MODELS_FILE": models}},
			"modes": modes,
		},
	}}
	data, err := yaml.Marshal(reg)
	if err != nil {
		t.Fatal(err)
	}
	registry = filepath.Join(dir, "agents.yaml")
	if err := os.WriteFile(registry, data, 0o644); err != nil {
		t.Fatal(err)
	}
	return registry, log
}

// fakeCall 是假执行器日志里的一条记录。
type fakeCall struct {
	Agent  string          `json:"agent"` // 注册表里的 id（SNW_FAKE_NAME）
	Dir    string          `json:"dir"`
	Method string          `json:"method"`
	Params json.RawMessage `json:"params"`
	Result json.RawMessage `json:"result"`
	Error  *rpcError       `json:"error"`
}

func fakeCalls(t *testing.T, log string, methods ...string) []fakeCall {
	t.Helper()
	data, err := os.ReadFile(log)
	if err != nil && !os.IsNotExist(err) {
		t.Fatal(err)
	}
	var out []fakeCall
	for line := range strings.SplitSeq(string(data), "\n") {
		var c fakeCall
		if json.Unmarshal([]byte(line), &c) != nil {
			continue
		}
		for _, m := range methods {
			if c.Method == m {
				out = append(out, c)
			}
		}
	}
	return out
}
