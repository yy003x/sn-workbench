//go:build unix

package session_test

import (
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
)

// mode_not_supported、full-access 未开启、invalid_option_value，以及其他请求校验错误。
func TestSessionValidationErrors(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: limits("prompt_max_bytes", 64)})
	post := func(body map[string]any, status int, code string) apitypes.Problem {
		t.Helper()
		return h.problem("POST", "/api/sessions", body, status, code)
	}
	// full-access 未开启：注册表里有这一档，但 policy.allow_full_access 为 false。
	p := post(h.sessionBody("mock", "full-access", "hi"), http.StatusBadRequest, apitypes.CodeModeNotSupported)
	if !strings.Contains(p.Detail, "allow_full_access") {
		t.Errorf("detail 应说明 allow_full_access：%q", p.Detail)
	}
	// 注册表里没有这一档。
	p = post(h.sessionBody("pyexample", "full-access", "hi"), http.StatusBadRequest, apitypes.CodeModeNotSupported)
	if !strings.Contains(p.Detail, "read-only") {
		t.Errorf("detail 应列出可用的权限档：%q", p.Detail)
	}
	// model、effort 的取值不在探测到的选项里。
	p = post(h.sessionBody("mock", "", "hi", "model", "mock-huge"), http.StatusBadRequest, apitypes.CodeInvalidOptionValue)
	if !strings.Contains(p.Detail, "mock-small") || !strings.Contains(p.Detail, "mock-large") {
		t.Errorf("detail 应列出允许的取值：%q", p.Detail)
	}
	p = post(h.sessionBody("mock", "", "hi", "effort", "extreme"), http.StatusBadRequest, apitypes.CodeInvalidOptionValue)
	if !strings.Contains(p.Detail, "low") || !strings.Contains(p.Detail, "high") {
		t.Errorf("detail 应列出允许的取值：%q", p.Detail)
	}
	// 没有 thought_level 配置项的执行器不支持 effort。
	post(h.sessionBody("pyexample", "", "hi", "effort", "high"), http.StatusBadRequest, apitypes.CodeOptionUnsupported)
	post(h.sessionBody("nope", "", "hi"), http.StatusBadRequest, apitypes.CodeUnknownAgent)
	post(map[string]any{"agent": "mock", "workspace": "/", "prompt": "hi"}, http.StatusBadRequest, apitypes.CodeWorkspaceNotAllowed)
	post(map[string]any{"agent": "mock", "workspace": filepath.Join(h.srv.Workspace, "missing"), "prompt": "hi"}, http.StatusBadRequest, apitypes.CodeWorkspaceNotFound)
	post(map[string]any{"agent": "mock", "workspace": "relative/dir", "prompt": "hi"}, http.StatusBadRequest, apitypes.CodeInvalidRequest)
	post(h.sessionBody("mock", "", strings.Repeat("x", 65)), http.StatusBadRequest, apitypes.CodePromptTooLarge)
	post(h.sessionBody("mock", "", "   "), http.StatusBadRequest, apitypes.CodeInvalidRequest)
	post(h.sessionBody("mock", "", "hi", "bogus", 1), http.StatusUnprocessableEntity, apitypes.CodeValidationFailed)
	post(h.sessionBody("mock", "yolo", "hi"), http.StatusUnprocessableEntity, apitypes.CodeValidationFailed)
	h.problem("POST", "/api/sessions?wait=1&stream=1", h.sessionBody("mock", "", "hi"), http.StatusBadRequest, apitypes.CodeInvalidRequest)
	h.problem("POST", "/api/sessions?wait=soon", h.sessionBody("mock", "", "hi"), http.StatusBadRequest, apitypes.CodeInvalidRequest)
	h.problem("POST", "/api/sessions?stream=1", h.sessionBody("mock", "", ""), http.StatusBadRequest, apitypes.CodeInvalidRequest)
	// 校验失败的请求不会留下会话。
	var list apitypes.SessionList
	h.call("GET", "/api/sessions", nil, http.StatusOK, &list)
	if len(list.Sessions) != 0 {
		t.Errorf("校验失败的请求留下了会话：%+v", list.Sessions)
	}
	h.problem("GET", "/api/sessions/ses_nope", nil, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("POST", "/api/sessions/ses_nope/turns", map[string]any{"prompt": "x"}, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("GET", "/api/sessions/ses_nope/turns/trn_nope", nil, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("POST", "/api/sessions/ses_nope/cancel", nil, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("POST", "/api/sessions/ses_nope/permissions/prm_nope", map[string]any{"optionId": "x"}, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("DELETE", "/api/sessions/ses_nope", nil, http.StatusNotFound, apitypes.CodeNotFound)
}

// 每个会话最多排队 max_queued_turns 个轮次，超过时 429 queue_full。
func TestSessionQueueFull(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: limits("max_queued_turns", 1)})
	res := h.createAsync(h.sessionBody("mock", "", "scenario:slow"))
	sid := res.Session.ID
	h.waitTurnStatus(sid, res.Turn.ID, apitypes.TurnRunning)
	h.turnAsync(sid, "queued")
	h.problem("POST", "/api/sessions/"+sid+"/turns", map[string]any{"prompt": "one too many"}, http.StatusTooManyRequests, apitypes.CodeQueueFull)
	if got := h.cancel(sid, ""); len(got) != 2 {
		t.Errorf("canceled_turns = %v", got)
	}
}

// 全局并发：max_running_turns 为 1 时，另一个会话的轮次排队等名额。
func TestSessionGlobalTurnLimit(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: limits("max_running_turns", 1)})
	a := h.createAsync(h.sessionBody("mock", "", "scenario:slow 800"))
	h.waitTurnStatus(a.Session.ID, a.Turn.ID, apitypes.TurnRunning)
	b := h.createAsync(h.sessionBody("mock", "", "second session"))
	// b 的进程照常启动，但轮次要等 a 结束。
	h.waitSessionStatus(b.Session.ID, apitypes.SessionReady)
	if s := h.turn(b.Session.ID, b.Turn.ID).Status; s != apitypes.TurnQueued {
		t.Errorf("名额被占用时 b 的轮次状态为 %s", s)
	}
	ta := h.waitFinished(a.Session.ID, a.Turn.ID)
	tb := h.waitFinished(b.Session.ID, b.Turn.ID)
	if ta.Status != apitypes.TurnSucceeded || tb.Status != apitypes.TurnSucceeded || *tb.StartedAt < *ta.FinishedAt {
		t.Errorf("轮次 = %+v / %+v", ta, tb)
	}
}

// 在线进程上限：超过 max_live_sessions 时回收最久没用的空闲会话。
func TestSessionLiveProcessLimit(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: limits("max_live_sessions", 1)})
	a := h.createWait(h.sessionBody("mock", "", "first"))
	b := h.createWait(h.sessionBody("mock", "", "second"))
	if b.Session.Status != apitypes.SessionReady {
		t.Fatalf("b = %+v", b.Session)
	}
	h.waitSessionStatus(a.Session.ID, apitypes.SessionDetached)
	if s := h.detail(b.Session.ID).Session.Status; s != apitypes.SessionReady {
		t.Errorf("最近用过的 b 不应被回收：%s", s)
	}
	// a 再用时续接，b 变成最久没用的，被回收。
	again := h.turnWait(a.Session.ID, "again")
	if again.Turn.Status != apitypes.TurnSucceeded {
		t.Fatalf("a 续接后的轮次 = %+v", again.Turn)
	}
	h.waitSessionStatus(b.Session.ID, apitypes.SessionDetached)
}

// PATCH：有轮次在运行时 409 session_busy；ready 时立即应用；detached 时先保存、续接时应用；标题可以清空。
func TestSessionPatch(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: limits("idle_timeout", "1s")})
	res := h.createAsync(h.sessionBody("mock", "", "scenario:slow"))
	sid := res.Session.ID
	h.waitTurnStatus(sid, res.Turn.ID, apitypes.TurnRunning)
	h.problem("PATCH", "/api/sessions/"+sid, map[string]any{"title": "x"}, http.StatusConflict, apitypes.CodeSessionBusy)
	h.cancel(sid, "")

	var s apitypes.Session
	h.call("PATCH", "/api/sessions/"+sid, map[string]any{"model": "mock-large", "mode": "workspace-write", "title": "renamed"}, http.StatusOK, &s)
	if deref(s.Model) != "mock-large" || s.Mode != "workspace-write" || deref(s.Title) != "renamed" {
		t.Errorf("PATCH 后 = %+v", s)
	}
	acpID := deref(s.ACPSessionID)
	configs := callsFor(h.mockCalls("session/set_config_option"), acpID)
	if len(configs) != 1 || !strings.Contains(string(configs[0].Params), `"configId":"model"`) || !strings.Contains(string(configs[0].Params), `"value":"mock-large"`) {
		t.Errorf("ready 时应立即设置 model：%+v", configs)
	}
	modes := callsFor(h.mockCalls("session/set_mode"), acpID)
	if len(modes) != 2 || !strings.Contains(string(modes[1].Params), `"modeId":"acceptEdits"`) {
		t.Errorf("ready 时应立即切换权限档映射：%+v", modes)
	}
	h.problem("PATCH", "/api/sessions/"+sid, map[string]any{"model": "mock-huge"}, http.StatusBadRequest, apitypes.CodeInvalidOptionValue)
	h.problem("PATCH", "/api/sessions/"+sid, map[string]any{"mode": "full-access"}, http.StatusBadRequest, apitypes.CodeModeNotSupported)
	h.call("PATCH", "/api/sessions/"+sid, map[string]any{"title": ""}, http.StatusOK, &s)
	if s.Title != nil {
		t.Errorf("空标题应清除标题：%+v", s.Title)
	}

	// detached：先保存，续接时应用。
	h.waitSessionStatus(sid, apitypes.SessionDetached)
	h.call("PATCH", "/api/sessions/"+sid, map[string]any{"effort": "high"}, http.StatusOK, &s)
	if deref(s.Effort) != "high" || s.Status != apitypes.SessionDetached {
		t.Errorf("detached 时 PATCH = %+v", s)
	}
	if n := len(callsFor(h.mockCalls("session/set_config_option"), acpID)); n != 1 {
		t.Errorf("detached 时不应调用执行器：set_config_option %d 次", n)
	}
	h.turnWait(sid, "after patch")
	configs = callsFor(h.mockCalls("session/set_config_option"), acpID)
	var got []string
	for _, c := range configs[1:] {
		var p struct {
			ConfigID string `json:"configId"`
			Value    string `json:"value"`
		}
		json.Unmarshal(c.Params, &p)
		got = append(got, p.ConfigID+"="+p.Value)
	}
	if !slices.Equal(got, []string{"model=mock-large", "thought_level=high"}) {
		t.Errorf("续接后应用的设置 = %v", got)
	}
}

// DELETE：取消轮次、结束进程，会话变为 closed，历史保留；之后的写操作返回 409 session_closed。
func TestSessionClose(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createAsync(h.sessionBody("mock", "", "scenario:slow"))
	sid := res.Session.ID
	h.waitTurnStatus(sid, res.Turn.ID, apitypes.TurnRunning)
	queued := h.turnAsync(sid, "queued")
	pid := h.mockPID(deref(h.detail(sid).Session.ACPSessionID))
	var s apitypes.Session
	h.call("DELETE", "/api/sessions/"+sid, nil, http.StatusOK, &s)
	if s.Status != apitypes.SessionClosed || s.ClosedAt == nil {
		t.Errorf("DELETE 后 = %+v", s)
	}
	for _, id := range []string{res.Turn.ID, queued.Turn.ID} {
		if st := h.turn(sid, id).Status; st != apitypes.TurnCanceled {
			t.Errorf("轮次 %s 状态为 %s", id, st)
		}
	}
	if alive(pid) {
		t.Errorf("关闭后进程 %d 还在", pid)
	}
	h.problem("POST", "/api/sessions/"+sid+"/turns", map[string]any{"prompt": "x"}, http.StatusConflict, apitypes.CodeSessionClosed)
	h.problem("PATCH", "/api/sessions/"+sid, map[string]any{"title": "x"}, http.StatusConflict, apitypes.CodeSessionClosed)
	h.call("DELETE", "/api/sessions/"+sid, nil, http.StatusOK, &s)
	if s.Status != apitypes.SessionClosed {
		t.Errorf("重复 DELETE = %+v", s)
	}
	if d := h.detail(sid); len(d.Turns) != 2 {
		t.Errorf("历史应保留：%+v", d.Turns)
	}
}

// 会话列表：筛选、分页、计数。
func TestSessionList(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	var ids []string
	for i := range 3 {
		res := h.createWait(h.sessionBody("mock", "", fmt.Sprintf("hello %d", i)))
		ids = append(ids, res.Session.ID)
	}
	py := h.createWait(h.sessionBody("pyexample", "", "hello py"))
	var page apitypes.SessionList
	h.call("GET", "/api/sessions?limit=2", nil, http.StatusOK, &page)
	if len(page.Sessions) != 2 || page.NextCursor == nil || page.Sessions[0].ID != py.Session.ID {
		t.Fatalf("第一页 = %+v", page)
	}
	if page.Sessions[0].TurnCount != 1 {
		t.Errorf("turn_count = %d", page.Sessions[0].TurnCount)
	}
	var rest apitypes.SessionList
	h.call("GET", "/api/sessions?limit=2&cursor="+*page.NextCursor, nil, http.StatusOK, &rest)
	if len(rest.Sessions) != 2 || rest.NextCursor != nil {
		t.Errorf("第二页 = %+v", rest)
	}
	var mocks apitypes.SessionList
	h.call("GET", "/api/sessions?agent=mock&status=ready&workspace="+h.srv.Workspace, nil, http.StatusOK, &mocks)
	if len(mocks.Sessions) != 3 {
		t.Errorf("按执行器、状态和工作区筛选 = %+v", mocks.Sessions)
	}
	h.problem("GET", "/api/sessions?cursor=garbage", nil, http.StatusBadRequest, apitypes.CodeInvalidRequest)
	h.problem("GET", "/api/sessions?status=weird", nil, http.StatusUnprocessableEntity, apitypes.CodeValidationFailed)
}

// GET /api/agents 和 POST /api/agents/{id}/probe。
func TestSessionAgentsAPI(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	var probed apitypes.Agent
	h.call("POST", "/api/agents/mock/probe", nil, http.StatusOK, &probed)
	if !probed.Available || probed.Capabilities == nil || probed.ProbedAt == nil || probed.ProbeError != nil {
		t.Fatalf("探测结果 = %+v", probed)
	}
	c := probed.Capabilities
	if !c.LoadSession || !c.ResumeSession || !c.CloseSession {
		t.Errorf("mock 的能力 = %+v", c)
	}
	if !slices.Equal(probed.Modes, []string{"read-only", "workspace-write", "ask"}) {
		t.Errorf("full-access 没开启时不应列出：%v", probed.Modes)
	}
	var categories []string
	for _, o := range probed.ConfigOptions {
		categories = append(categories, deref(o.Category))
		if deref(o.Category) == "model" && (len(o.Options) != 2 || deref(o.CurrentValue) != "mock-small") {
			t.Errorf("model 配置项 = %+v", o)
		}
	}
	if !slices.Contains(categories, "model") || !slices.Contains(categories, "thought_level") {
		t.Errorf("配置项 = %+v", probed.ConfigOptions)
	}
	var native []string
	for _, m := range probed.NativeModes {
		native = append(native, m.ID)
	}
	if !slices.Contains(native, "plan") || !slices.Contains(native, "acceptEdits") {
		t.Errorf("原生模式 = %v", native)
	}
	var list apitypes.AgentList
	h.call("GET", "/api/agents", nil, http.StatusOK, &list)
	if len(list.Agents) != 2 || list.Agents[0].ID != "mock" || list.Agents[1].ID != "pyexample" {
		t.Fatalf("执行器列表 = %+v", list.Agents)
	}
	if list.Agents[0].Capabilities == nil {
		t.Errorf("列表应带上探测缓存：%+v", list.Agents[0])
	}
	py := list.Agents[1]
	if !py.Available || py.Isolation != "partial" || !slices.Equal(py.Modes, []string{"read-only", "workspace-write", "ask"}) {
		t.Errorf("pyexample = %+v", py)
	}
	h.problem("POST", "/api/agents/nope/probe", nil, http.StatusNotFound, apitypes.CodeNotFound)
}

// 轮次事件的 data：turn.* 是 Turn，session.* 是 Session，permission.* 是 Permission，agent.update 是 ACP 的 update 原样。
func TestSessionEventPayloads(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "ask", "scenario:edit-in"))
	p := res.PendingPermissions[0]
	h.decide(res.Session.ID, p.ID, optionOfKind(t, p, "allow_once"))
	h.waitFinished(res.Session.ID, res.Turn.ID)
	h.flushEvents()
	seen := map[string]bool{}
	for _, ev := range h.events(res.Session.ID) {
		seen[ev.Type] = true
		var probe map[string]json.RawMessage
		if err := json.Unmarshal(ev.Data, &probe); err != nil {
			t.Errorf("%s 的 data 不是对象：%s", ev.Type, ev.Data)
			continue
		}
		switch ev.Type {
		case events.SessionCreated, events.SessionStatus:
			if _, ok := probe["acp_session_id"]; !ok || string(probe["id"]) != `"`+res.Session.ID+`"` {
				t.Errorf("%s 的 data 应是 Session：%s", ev.Type, ev.Data)
			}
		case events.TurnQueued, events.TurnStarted, events.TurnFinished:
			if _, ok := probe["stop_reason"]; !ok || deref(ev.TurnID) != res.Turn.ID {
				t.Errorf("%s 的 data 应是 Turn：%s", ev.Type, ev.Data)
			}
		case events.PermissionRequested, events.PermissionResolved:
			if _, ok := probe["tool_call"]; !ok {
				t.Errorf("%s 的 data 应是 Permission：%s", ev.Type, ev.Data)
			}
		case events.AgentUpdate:
			if _, ok := probe["sessionUpdate"]; !ok {
				t.Errorf("agent.update 的 data 应是 ACP 的 update：%s", ev.Data)
			}
		}
	}
	for _, want := range []string{events.SessionCreated, events.SessionStatus, events.TurnQueued, events.TurnStarted,
		events.TurnFinished, events.PermissionRequested, events.PermissionResolved, events.AgentUpdate} {
		if !seen[want] {
			t.Errorf("没有 %s 事件", want)
		}
	}
}

// 命令或 requires 找不到的执行器：列表里标为不可用并带上 install_hint；探测不启动进程；新建会话返回
// 400 agent_unavailable，detail 带上安装提示。
func TestSessionAgentUnavailable(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	reg := `agents:
  - id: ghost
    name: Ghost
    command: snw-no-such-command
    isolation: partial
    install_hint: npm install -g ghost-acp
    modes: {read-only: {}}
  - id: needy
    name: Needy
    command: /bin/sh
    requires: [snw-no-such-tool]
    isolation: partial
    modes: {read-only: {}}
`
	path := filepath.Join(dir, "agents.yaml")
	if err := os.WriteFile(path, []byte(reg), 0o644); err != nil {
		t.Fatal(err)
	}
	h := newHarness(t, harnessOptions{Config: map[string]any{"agents_file": path}})
	var list apitypes.AgentList
	h.call("GET", "/api/agents", nil, http.StatusOK, &list)
	if len(list.Agents) != 2 {
		t.Fatalf("执行器列表 = %+v", list.Agents)
	}
	ghost, needy := list.Agents[0], list.Agents[1]
	if ghost.Available || deref(ghost.InstallHint) != "npm install -g ghost-acp" || !strings.Contains(deref(ghost.UnavailableReason), "snw-no-such-command") {
		t.Errorf("ghost = %+v", ghost)
	}
	if needy.Available || !strings.Contains(deref(needy.UnavailableReason), "snw-no-such-tool") {
		t.Errorf("needy = %+v", needy)
	}
	var probed apitypes.Agent
	h.call("POST", "/api/agents/ghost/probe", nil, http.StatusOK, &probed)
	if probed.Available || probed.Capabilities != nil {
		t.Errorf("探测结果 = %+v", probed)
	}
	p := h.problem("POST", "/api/sessions", h.sessionBody("ghost", "", "hi"), http.StatusBadRequest, apitypes.CodeAgentUnavailable)
	if !strings.Contains(p.Detail, "npm install -g ghost-acp") {
		t.Errorf("detail 应带上安装提示：%q", p.Detail)
	}
	var sessions apitypes.SessionList
	h.call("GET", "/api/sessions", nil, http.StatusOK, &sessions)
	if len(sessions.Sessions) != 0 {
		t.Errorf("不应留下会话：%+v", sessions.Sessions)
	}
}
