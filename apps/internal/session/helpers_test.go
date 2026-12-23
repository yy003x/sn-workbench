//go:build unix

package session_test

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/testutil"
)

// waitTimeout 是测试里等待一个状态出现的上限。
const waitTimeout = 30 * time.Second

// harness 是一个进程内的服务和访问它的客户端（经 Unix socket）。
type harness struct {
	t   *testing.T
	srv *testutil.Server
	c   *http.Client
}

type harnessOptions struct {
	// Config 覆盖配置的顶层字段，例如 "limits"、"policy"。
	Config map[string]any
	// MockEnv 是 mock 额外的环境变量，例如 SNW_MOCK_NO_RESUME=1。
	MockEnv map[string]string
	// Restart 不为 nil 时复用它的数据目录（模拟重启）。
	Restart *testutil.Server
}

func newHarness(t *testing.T, o harnessOptions) *harness {
	t.Helper()
	testutil.RequireAgents(t)
	srv := testutil.StartServer(t, testutil.ServerOptions{
		Config:  o.Config,
		Agents:  testutil.RegistryOptions{MockEnv: o.MockEnv},
		Restart: o.Restart,
	})
	c := testutil.UnixClient(srv.Socket)
	c.Timeout = 2 * time.Minute
	return &harness{t: t, srv: srv, c: c}
}

// limits 返回只覆盖 limits 里几项的配置（其余用默认值）。
func limits(kv ...any) map[string]any {
	m := map[string]any{}
	for i := 0; i+1 < len(kv); i += 2 {
		m[kv[i].(string)] = kv[i+1]
	}
	return map[string]any{"limits": m}
}

func merge(ms ...map[string]any) map[string]any {
	out := map[string]any{}
	for _, m := range ms {
		for k, v := range m {
			out[k] = v
		}
	}
	return out
}

// request 发请求，返回响应和读完的 body。
func (h *harness) request(method, path string, body any, header ...string) (*http.Response, []byte) {
	h.t.Helper()
	var r io.Reader
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			h.t.Fatal(err)
		}
		r = bytes.NewReader(data)
	}
	req, err := http.NewRequest(method, "http://local"+path, r)
	if err != nil {
		h.t.Fatal(err)
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	for i := 0; i+1 < len(header); i += 2 {
		req.Header.Set(header[i], header[i+1])
	}
	resp, err := h.c.Do(req)
	if err != nil {
		h.t.Fatalf("%s %s：%v", method, path, err)
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(resp.Body)
	if err != nil {
		h.t.Fatalf("%s %s：读响应失败：%v", method, path, err)
	}
	return resp, data
}

// call 发请求并检查状态码，把 JSON 响应解到 out（out 可以为 nil）。
func (h *harness) call(method, path string, body any, want int, out any) *http.Response {
	h.t.Helper()
	resp, data := h.request(method, path, body)
	if resp.StatusCode != want {
		h.t.Fatalf("%s %s：状态码 %d，期望 %d；响应：%s", method, path, resp.StatusCode, want, data)
	}
	if out != nil {
		if err := json.Unmarshal(data, out); err != nil {
			h.t.Fatalf("%s %s：解析响应失败：%v；响应：%s", method, path, err, data)
		}
	}
	return resp
}

// problem 发请求，期望得到 status 和错误码 code，返回问题详情。
func (h *harness) problem(method, path string, body any, status int, code string) apitypes.Problem {
	h.t.Helper()
	resp, data := h.request(method, path, body)
	var p apitypes.Problem
	json.Unmarshal(data, &p)
	if resp.StatusCode != status || p.Code != code {
		h.t.Fatalf("%s %s：得到 %d %q，期望 %d %q；响应：%s", method, path, resp.StatusCode, p.Code, status, code, data)
	}
	if ct := resp.Header.Get("Content-Type"); !strings.HasPrefix(ct, apitypes.ProblemContentType) {
		h.t.Errorf("%s %s：错误的 Content-Type 为 %q", method, path, ct)
	}
	return p
}

func (h *harness) sessionBody(agent, mode, prompt string, extra ...any) map[string]any {
	b := map[string]any{"agent": agent, "workspace": h.srv.Workspace}
	if mode != "" {
		b["mode"] = mode
	}
	if prompt != "" {
		b["prompt"] = prompt
	}
	for i := 0; i+1 < len(extra); i += 2 {
		b[extra[i].(string)] = extra[i+1]
	}
	return b
}

// createWait 用 ?wait=1 新建会话，期望 200。
func (h *harness) createWait(body map[string]any) apitypes.TurnResult {
	h.t.Helper()
	var res apitypes.TurnResult
	h.call("POST", "/api/sessions?wait=1", body, http.StatusOK, &res)
	return res
}

// createAsync 不带参数新建会话，期望 202。
func (h *harness) createAsync(body map[string]any) apitypes.TurnResult {
	h.t.Helper()
	var res apitypes.TurnResult
	h.call("POST", "/api/sessions", body, http.StatusAccepted, &res)
	return res
}

// turnWait 用 ?wait=1 追问，期望 200。
func (h *harness) turnWait(sessionID, prompt string) apitypes.TurnResult {
	h.t.Helper()
	var res apitypes.TurnResult
	h.call("POST", "/api/sessions/"+sessionID+"/turns?wait=1", map[string]any{"prompt": prompt}, http.StatusOK, &res)
	return res
}

// turnAsync 不带参数追问，期望 202。
func (h *harness) turnAsync(sessionID, prompt string) apitypes.TurnResult {
	h.t.Helper()
	var res apitypes.TurnResult
	h.call("POST", "/api/sessions/"+sessionID+"/turns", map[string]any{"prompt": prompt}, http.StatusAccepted, &res)
	return res
}

func (h *harness) turn(sessionID, turnID string) apitypes.Turn {
	h.t.Helper()
	var t apitypes.Turn
	h.call("GET", "/api/sessions/"+sessionID+"/turns/"+turnID, nil, http.StatusOK, &t)
	return t
}

func (h *harness) detail(sessionID string) apitypes.SessionDetail {
	h.t.Helper()
	var d apitypes.SessionDetail
	h.call("GET", "/api/sessions/"+sessionID, nil, http.StatusOK, &d)
	return d
}

// waitTurn 轮询轮次，直到 ok 返回 true。
func (h *harness) waitTurn(sessionID, turnID string, what string, ok func(apitypes.Turn) bool) apitypes.Turn {
	h.t.Helper()
	deadline := time.Now().Add(waitTimeout)
	for {
		t := h.turn(sessionID, turnID)
		if ok(t) {
			return t
		}
		if time.Now().After(deadline) {
			h.t.Fatalf("等轮次 %s %s 超时，当前：%+v", turnID, what, t)
		}
		time.Sleep(50 * time.Millisecond)
	}
}

func (h *harness) waitTurnStatus(sessionID, turnID string, statuses ...string) apitypes.Turn {
	h.t.Helper()
	return h.waitTurn(sessionID, turnID, strings.Join(statuses, "|"), func(t apitypes.Turn) bool { return slices.Contains(statuses, t.Status) })
}

func (h *harness) waitFinished(sessionID, turnID string) apitypes.Turn {
	h.t.Helper()
	return h.waitTurnStatus(sessionID, turnID, apitypes.TurnSucceeded, apitypes.TurnFailed, apitypes.TurnCanceled, apitypes.TurnInterrupted)
}

// waitSessionStatus 轮询会话，直到状态为 status。
func (h *harness) waitSessionStatus(sessionID, status string) apitypes.Session {
	h.t.Helper()
	deadline := time.Now().Add(waitTimeout)
	for {
		s := h.detail(sessionID).Session
		if s.Status == status {
			return s
		}
		if time.Now().After(deadline) {
			h.t.Fatalf("等会话 %s 变为 %s 超时，当前：%+v", sessionID, status, s)
		}
		time.Sleep(50 * time.Millisecond)
	}
}

// events 返回会话的全部事件（JSON 分页取完）。
func (h *harness) events(sessionID string) []apitypes.Event {
	h.t.Helper()
	var all []apitypes.Event
	after := int64(0)
	for {
		var page apitypes.EventPage
		h.call("GET", fmt.Sprintf("/api/sessions/%s/events?after=%d&limit=1000", sessionID, after), nil, http.StatusOK, &page)
		all = append(all, page.Events...)
		if len(page.Events) == 0 {
			return all
		}
		after = page.NextAfter
	}
}

// flushEvents 等事件写进库（事件总线按 50 毫秒成批写入）。
func (h *harness) flushEvents() {
	h.t.Helper()
	if err := h.srv.App.Bus.Flush(h.t.Context()); err != nil {
		h.t.Fatal(err)
	}
}

func (h *harness) cancel(sessionID, turnID string) []string {
	h.t.Helper()
	var body any
	if turnID != "" {
		body = map[string]any{"turn_id": turnID}
	}
	var res apitypes.CancelResult
	h.call("POST", "/api/sessions/"+sessionID+"/cancel", body, http.StatusOK, &res)
	return res.CanceledTurns
}

func (h *harness) decide(sessionID, permissionID, optionID string) apitypes.Permission {
	h.t.Helper()
	var p apitypes.Permission
	h.call("POST", "/api/sessions/"+sessionID+"/permissions/"+permissionID, map[string]any{"optionId": optionID}, http.StatusOK, &p)
	return p
}

// optionOfKind 返回审批里第一个 kind 为 kind 的选项。
func optionOfKind(t *testing.T, p apitypes.Permission, kind string) string {
	t.Helper()
	for _, o := range p.Options {
		if o.Kind == kind {
			return o.OptionID
		}
	}
	t.Fatalf("审批 %s 没有 kind 为 %s 的选项：%+v", p.ID, kind, p.Options)
	return ""
}

// mockCall 是 mock 的 calls.jsonl 里的一条记录。
type mockCall struct {
	PID    int             `json:"pid"`
	Method string          `json:"method"`
	Params json.RawMessage `json:"params"`
	Result json.RawMessage `json:"result"`
	Error  json.RawMessage `json:"error"`
}

// mockCalls 读取 mock 记录的客户端调用，只保留 method 在 methods 里的（methods 为空时全部）。
func (h *harness) mockCalls(methods ...string) []mockCall {
	h.t.Helper()
	data, err := os.ReadFile(filepath.Join(h.srv.MockState, "calls.jsonl"))
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		h.t.Fatal(err)
	}
	var out []mockCall
	for line := range strings.SplitSeq(string(data), "\n") {
		if strings.TrimSpace(line) == "" {
			continue
		}
		var c mockCall
		if err := json.Unmarshal([]byte(line), &c); err != nil {
			continue // 进程被杀时可能留下不完整的一行
		}
		if len(methods) == 0 || slices.Contains(methods, c.Method) {
			out = append(out, c)
		}
	}
	return out
}

// callsFor 返回 params.sessionId 为 acpID 的调用。
func callsFor(calls []mockCall, acpID string) []mockCall {
	var out []mockCall
	for _, c := range calls {
		var p struct {
			SessionID string `json:"sessionId"`
		}
		json.Unmarshal(c.Params, &p)
		if p.SessionID == acpID {
			out = append(out, c)
		}
	}
	return out
}

// mockPID 返回创建了 ACP 会话 acpID 的 mock 进程（session/new 的结果里有 sessionId）。
func (h *harness) mockPID(acpID string) int {
	h.t.Helper()
	for _, c := range h.mockCalls("session/new") {
		var r struct {
			SessionID string `json:"sessionId"`
		}
		json.Unmarshal(c.Result, &r)
		if r.SessionID == acpID {
			return c.PID
		}
	}
	h.t.Fatalf("mock 没有记录 ACP 会话 %s 的 session/new", acpID)
	return 0
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

// updateKind 返回 agent.update 事件的 sessionUpdate 和文本。
func updateKind(ev apitypes.Event) (kind, text string) {
	var u struct {
		SessionUpdate string `json:"sessionUpdate"`
		Content       struct {
			Type string `json:"type"`
			Text string `json:"text"`
		} `json:"content"`
	}
	json.Unmarshal(ev.Data, &u)
	return u.SessionUpdate, u.Content.Text
}

// eventsOf 返回类型为 typ、属于轮次 turnID 的事件（turnID 为 "*" 时不限）。
func eventsOf(evs []apitypes.Event, typ, turnID string) []apitypes.Event {
	var out []apitypes.Event
	for _, ev := range evs {
		if ev.Type != typ {
			continue
		}
		if turnID != "*" && deref(ev.TurnID) != turnID {
			continue
		}
		out = append(out, ev)
	}
	return out
}

// sseEvent 是 SSE 流里的一个事件。
type sseEvent struct {
	ID    string
	Event string
	Data  []byte
}

// readSSE 逐个读出 SSE 事件交给 fn，fn 返回 false 或流结束时返回。
func readSSE(r io.Reader, fn func(sseEvent) bool) error {
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 0, 64<<10), 16<<20)
	var ev sseEvent
	var data [][]byte
	for sc.Scan() {
		line := sc.Text()
		switch {
		case line == "":
			if ev.Event == "" && len(data) == 0 && ev.ID == "" {
				continue
			}
			ev.Data = bytes.Join(data, []byte("\n"))
			if !fn(ev) {
				return nil
			}
			ev, data = sseEvent{}, nil
		case strings.HasPrefix(line, "id: "):
			ev.ID = strings.TrimPrefix(line, "id: ")
		case strings.HasPrefix(line, "event: "):
			ev.Event = strings.TrimPrefix(line, "event: ")
		case strings.HasPrefix(line, "data: "):
			data = append(data, []byte(strings.TrimPrefix(line, "data: ")))
		}
	}
	return sc.Err()
}

// openSSE 发起 SSE 请求，返回响应（调用方负责关闭 Body）。
func (h *harness) openSSE(method, path string, body any, header ...string) *http.Response {
	h.t.Helper()
	var r io.Reader
	if body != nil {
		data, _ := json.Marshal(body)
		r = bytes.NewReader(data)
	}
	// SSE 没有总超时；给读流设一个上限，出错时让测试失败而不是一直挂着。
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	h.t.Cleanup(cancel)
	req, err := http.NewRequestWithContext(ctx, method, "http://local"+path, r)
	if err != nil {
		h.t.Fatal(err)
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	req.Header.Set("Accept", "text/event-stream")
	for i := 0; i+1 < len(header); i += 2 {
		req.Header.Set(header[i], header[i+1])
	}
	c := *h.c
	c.Timeout = 0
	resp, err := c.Do(req)
	if err != nil {
		h.t.Fatalf("%s %s：%v", method, path, err)
	}
	if resp.StatusCode != http.StatusOK || !strings.HasPrefix(resp.Header.Get("Content-Type"), "text/event-stream") {
		data, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		h.t.Fatalf("%s %s：期望 SSE，得到 %d %s：%s", method, path, resp.StatusCode, resp.Header.Get("Content-Type"), data)
	}
	return resp
}

// sseData 把 SSE 事件的 data 解成 v。
func sseData(t *testing.T, ev sseEvent, v any) {
	t.Helper()
	if err := json.Unmarshal(ev.Data, v); err != nil {
		t.Fatalf("解析 %s 事件失败：%v；data：%s", ev.Event, err, ev.Data)
	}
}

// subdir 在工作区里建一个子目录并返回路径。
func (h *harness) subdir(name string) string {
	h.t.Helper()
	dir := filepath.Join(h.srv.Workspace, name)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		h.t.Fatal(err)
	}
	return dir
}

// alive 报告进程是否还在。
func alive(pid int) bool {
	p, err := os.FindProcess(pid)
	if err != nil {
		return false
	}
	return p.Signal(syscall.Signal(0)) == nil
}
