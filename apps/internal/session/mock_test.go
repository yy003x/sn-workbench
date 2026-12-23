//go:build unix

package session_test

import (
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
)

// 新建会话的三种返回方式：?wait=1。
func TestSessionCreateWait(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	resp, data := h.request("POST", "/api/sessions?wait=1", h.sessionBody("mock", "", "hello from wait"))
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("状态码 %d：%s", resp.StatusCode, data)
	}
	var res apitypes.TurnResult
	if err := json.Unmarshal(data, &res); err != nil {
		t.Fatal(err)
	}
	if loc := resp.Header.Get("Location"); loc != "/api/sessions/"+res.Session.ID {
		t.Errorf("Location = %q", loc)
	}
	s, turn := res.Session, res.Turn
	if !strings.HasPrefix(s.ID, "ses_") || !strings.HasPrefix(turn.ID, "trn_") {
		t.Errorf("id 前缀不对：%s %s", s.ID, turn.ID)
	}
	if s.Status != apitypes.SessionReady || s.Mode != "read-only" || s.Agent != "mock" || s.Workspace != h.srv.Workspace {
		t.Errorf("会话 = %+v", s)
	}
	if deref(s.ACPSessionID) == "" || s.TurnCount != 1 || deref(s.Title) != "hello from wait" {
		t.Errorf("会话 = %+v", s)
	}
	if turn.Status != apitypes.TurnSucceeded || deref(turn.StopReason) != "end_turn" || deref(turn.ResultText) != "hello from wait" || turn.Index != 1 {
		t.Errorf("轮次 = %+v", turn)
	}
	if len(turn.Usage) == 0 || string(turn.Usage) == "null" {
		t.Errorf("echo 报告了用量，轮次里却没有：%s", turn.Usage)
	}
	if turn.StartedAt == nil || turn.FinishedAt == nil || turn.Error != nil {
		t.Errorf("轮次 = %+v", turn)
	}
	if len(res.PendingPermissions) != 0 {
		t.Errorf("pending_permissions = %+v", res.PendingPermissions)
	}
	// read-only 映射到 mock 的 plan 模式，会话开始时设置一次。
	modes := callsFor(h.mockCalls("session/set_mode"), deref(s.ACPSessionID))
	if len(modes) != 1 || !strings.Contains(string(modes[0].Params), `"modeId":"plan"`) {
		t.Errorf("set_mode 调用 = %+v", modes)
	}
}

// 新建会话的三种返回方式：?stream=1。
func TestSessionCreateStream(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	resp := h.openSSE("POST", "/api/sessions?stream=1", h.sessionBody("mock", "", "hello from stream"))
	defer resp.Body.Close()
	var got []sseEvent
	if err := readSSE(resp.Body, func(ev sseEvent) bool {
		got = append(got, ev)
		return ev.Event != events.StreamEnd
	}); err != nil {
		t.Fatal(err)
	}
	if len(got) < 4 {
		t.Fatalf("事件太少：%+v", got)
	}
	first, last := got[0], got[len(got)-1]
	if first.Event != events.StreamSession || first.ID != "" || last.Event != events.StreamEnd || last.ID != "" {
		t.Fatalf("开头和结尾应是不带 id 的 session 和 end：%+v %+v", first, last)
	}
	var start, end apitypes.StreamEnvelope
	sseData(t, first, &start)
	sseData(t, last, &end)
	turnID := start.Turn.ID
	if start.Session.ID == "" || turnID == "" || end.Turn.ID != turnID || end.Session.ID != start.Session.ID {
		t.Fatalf("session 和 end 事件对不上：%+v / %+v", start, end)
	}
	if end.Turn.Status != apitypes.TurnSucceeded || deref(end.Turn.ResultText) != "hello from stream" {
		t.Errorf("end 里的轮次 = %+v", end.Turn)
	}
	var types []string
	prev := int64(0)
	text := ""
	for _, ev := range got[1 : len(got)-1] {
		seq, err := strconv.ParseInt(ev.ID, 10, 64)
		if err != nil || seq <= prev {
			t.Fatalf("事件 id 应递增：%+v", ev)
		}
		prev = seq
		var e apitypes.Event
		sseData(t, ev, &e)
		if e.Seq != seq || e.Type != ev.Event || deref(e.TurnID) != turnID || e.SessionID != start.Session.ID {
			t.Errorf("事件和这一轮对不上：%+v", e)
		}
		types = append(types, e.Type)
		if kind, s := updateKind(e); e.Type == events.AgentUpdate && kind == "agent_message_chunk" {
			text += s
		}
	}
	for _, want := range []string{events.TurnStarted, events.AgentUpdate, events.TurnFinished} {
		if !slices.Contains(types, want) {
			t.Errorf("流里没有 %s：%v", want, types)
		}
	}
	if types[len(types)-1] != events.TurnFinished {
		t.Errorf("end 之前的最后一个事件应是 turn.finished：%v", types)
	}
	if text != "hello from stream" {
		t.Errorf("片段拼起来是 %q", text)
	}
}

// 新建会话的三种返回方式：异步（202），以及没有 prompt 时 201。
func TestSessionCreateAsync(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	resp, data := h.request("POST", "/api/sessions", h.sessionBody("mock", "", "hello async"))
	if resp.StatusCode != http.StatusAccepted {
		t.Fatalf("状态码 %d：%s", resp.StatusCode, data)
	}
	var res apitypes.TurnResult
	json.Unmarshal(data, &res)
	if resp.Header.Get("Location") != "/api/sessions/"+res.Session.ID {
		t.Errorf("Location = %q", resp.Header.Get("Location"))
	}
	if res.Turn.Status != apitypes.TurnQueued && res.Turn.Status != apitypes.TurnRunning {
		t.Errorf("刚排入的轮次状态为 %s", res.Turn.Status)
	}
	turn := h.waitFinished(res.Session.ID, res.Turn.ID)
	if turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != "hello async" {
		t.Errorf("轮次 = %+v", turn)
	}

	// 没有 prompt：201，只创建会话；进程在后台启动。
	resp, data = h.request("POST", "/api/sessions", h.sessionBody("mock", "", "", "title", "空会话"))
	if resp.StatusCode != http.StatusCreated {
		t.Fatalf("状态码 %d：%s", resp.StatusCode, data)
	}
	var created apitypes.SessionCreated
	json.Unmarshal(data, &created)
	if created.Session.TurnCount != 0 || deref(created.Session.Title) != "空会话" || resp.Header.Get("Location") == "" {
		t.Errorf("会话 = %+v", created.Session)
	}
	var raw map[string]json.RawMessage
	json.Unmarshal(data, &raw)
	if _, ok := raw["turn"]; ok {
		t.Errorf("201 的 body 只有 session：%s", data)
	}
	h.waitSessionStatus(created.Session.ID, apitypes.SessionReady)

	// 没有 prompt 时 ?wait=1 等到进程就绪，仍然返回 201。
	var settled apitypes.SessionCreated
	h.call("POST", "/api/sessions?wait=1", h.sessionBody("mock", "", ""), http.StatusCreated, &settled)
	if settled.Session.Status != apitypes.SessionReady {
		t.Errorf("wait 之后会话状态为 %s", settled.Session.Status)
	}
}

// 追问时复用同一个 ACP 会话。
func TestSessionFollowUpReusesACPSession(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	first := h.createWait(h.sessionBody("mock", "", "first question"))
	second := h.turnWait(first.Session.ID, "second question")
	if second.Turn.Status != apitypes.TurnSucceeded || deref(second.Turn.ResultText) != "second question" || second.Turn.Index != 2 {
		t.Fatalf("第二轮 = %+v", second.Turn)
	}
	acpID := deref(first.Session.ACPSessionID)
	if acpID == "" || deref(second.Session.ACPSessionID) != acpID {
		t.Fatalf("ACP 会话变了：%q → %q", acpID, deref(second.Session.ACPSessionID))
	}
	if n := len(callsFor(h.mockCalls("session/new", "session/resume", "session/load"), acpID)); n != 0 {
		t.Errorf("追问不应再建立或续接 ACP 会话：%d 次", n)
	}
	var news int
	for _, c := range h.mockCalls("session/new") {
		if strings.Contains(string(c.Params), strconv.Quote(h.srv.Workspace)) {
			news++
		}
	}
	if news != 1 {
		t.Errorf("工作区下只应有一次 session/new，实际 %d 次", news)
	}
	prompts := callsFor(h.mockCalls("session/prompt"), acpID)
	if len(prompts) != 2 || prompts[0].PID != prompts[1].PID {
		t.Errorf("两轮应在同一个进程的同一个 ACP 会话里：%+v", prompts)
	}
	if second.Session.TurnCount != 2 {
		t.Errorf("turn_count = %d", second.Session.TurnCount)
	}
}

// 两个轮次排队后串行执行。
func TestSessionTurnsRunSerially(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	first := h.createAsync(h.sessionBody("mock", "", "scenario:slow 800"))
	sid := first.Session.ID
	second := h.turnAsync(sid, "after slow")
	if second.Turn.Status != apitypes.TurnQueued {
		t.Fatalf("第二轮应在排队：%+v", second.Turn)
	}
	h.waitTurnStatus(sid, first.Turn.ID, apitypes.TurnRunning)
	if s := h.turn(sid, second.Turn.ID).Status; s != apitypes.TurnQueued {
		t.Errorf("第一轮运行时第二轮的状态为 %s", s)
	}
	t1 := h.waitFinished(sid, first.Turn.ID)
	t2 := h.waitFinished(sid, second.Turn.ID)
	if t1.Status != apitypes.TurnSucceeded || t2.Status != apitypes.TurnSucceeded || deref(t2.ResultText) != "after slow" {
		t.Fatalf("轮次 = %+v / %+v", t1, t2)
	}
	if *t2.StartedAt < *t1.FinishedAt {
		t.Errorf("第二轮在第一轮结束前就开始了：%s < %s", *t2.StartedAt, *t1.FinishedAt)
	}
	h.flushEvents()
	var order []string
	for _, ev := range h.events(sid) {
		if ev.Type == events.TurnStarted || ev.Type == events.TurnFinished {
			order = append(order, ev.Type+":"+deref(ev.TurnID))
		}
	}
	want := []string{
		events.TurnStarted + ":" + first.Turn.ID, events.TurnFinished + ":" + first.Turn.ID,
		events.TurnStarted + ":" + second.Turn.ID, events.TurnFinished + ":" + second.Turn.ID,
	}
	if !slices.Equal(order, want) {
		t.Errorf("轮次事件顺序 = %v", order)
	}
}

// 取消运行中的轮次（slow 场景）。
func TestSessionCancelRunning(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createAsync(h.sessionBody("mock", "", "scenario:slow"))
	sid, tid := res.Session.ID, res.Turn.ID
	h.waitTurnStatus(sid, tid, apitypes.TurnRunning)
	start := time.Now()
	canceled := h.cancel(sid, "")
	if took := time.Since(start); took > 4*time.Second {
		t.Errorf("取消用了 %s；mock 收到 session/cancel 应立即结束", took)
	}
	if !slices.Equal(canceled, []string{tid}) {
		t.Fatalf("canceled_turns = %v", canceled)
	}
	turn := h.turn(sid, tid)
	if turn.Status != apitypes.TurnCanceled || deref(turn.StopReason) != "cancelled" || turn.Error != nil {
		t.Errorf("服务发起的取消应记为 canceled：%+v", turn)
	}
	if !strings.HasPrefix(deref(turn.ResultText), "tick 0\n") {
		t.Errorf("result_text = %q", deref(turn.ResultText))
	}
	// 进程还在，会话可以继续用。
	if s := h.detail(sid).Session; s.Status != apitypes.SessionReady {
		t.Errorf("取消后会话状态为 %s", s.Status)
	}
	if len(h.mockCalls("session/cancel")) != 1 {
		t.Errorf("应发出一次 session/cancel")
	}
	next := h.turnWait(sid, "still alive")
	if next.Turn.Status != apitypes.TurnSucceeded {
		t.Errorf("取消后的下一轮 = %+v", next.Turn)
	}
	if got := h.cancel(sid, ""); len(got) != 0 {
		t.Errorf("没有轮次时 canceled_turns = %v", got)
	}
}

// 取消排队中的轮次：直接变为 canceled，不接触执行器。
func TestSessionCancelQueued(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createAsync(h.sessionBody("mock", "", "scenario:slow"))
	sid := res.Session.ID
	queued := h.turnAsync(sid, "never runs")
	h.waitTurnStatus(sid, res.Turn.ID, apitypes.TurnRunning)
	canceled := h.cancel(sid, queued.Turn.ID)
	if !slices.Equal(canceled, []string{queued.Turn.ID}) {
		t.Fatalf("canceled_turns = %v", canceled)
	}
	q := h.turn(sid, queued.Turn.ID)
	if q.Status != apitypes.TurnCanceled || q.StartedAt != nil || q.StopReason != nil || q.FinishedAt == nil {
		t.Errorf("排队的轮次 = %+v", q)
	}
	if s := h.turn(sid, res.Turn.ID).Status; s != apitypes.TurnRunning {
		t.Errorf("运行中的轮次不应受影响，状态为 %s", s)
	}
	if n := len(h.mockCalls("session/cancel")); n != 0 {
		t.Errorf("取消排队的轮次不应发 session/cancel，发了 %d 次", n)
	}
	h.cancel(sid, "")
	if n := len(callsFor(h.mockCalls("session/prompt"), deref(h.detail(sid).Session.ACPSessionID))); n != 1 {
		t.Errorf("执行器只应收到一次 prompt，收到 %d 次", n)
	}
	h.flushEvents()
	fin := eventsOf(h.events(sid), events.TurnFinished, queued.Turn.ID)
	if len(fin) != 1 || !strings.Contains(string(fin[0].Data), `"status":"canceled"`) {
		t.Errorf("排队轮次的 turn.finished = %+v", fin)
	}
}

// crash 场景之后用 resume 续接；续接后重新应用权限档映射。
func TestSessionCrashThenResume(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "", "scenario:crash"))
	sid, acpID := res.Session.ID, deref(res.Session.ACPSessionID)
	turn := res.Turn
	if turn.Status != apitypes.TurnFailed || turn.Error == nil || turn.Error.Code != apitypes.ErrAgentCrashed {
		t.Fatalf("轮次 = %+v", turn)
	}
	if !strings.Contains(turn.Error.Message, "snw-mock-agent: crash scenario") || !strings.Contains(turn.Error.Message, "exit status 3") {
		t.Errorf("错误信息应附上退出码和 stderr 的最后几行：%q", turn.Error.Message)
	}
	if deref(turn.ResultText) != "crash: exiting mid-turn" {
		t.Errorf("result_text = %q", deref(turn.ResultText))
	}
	s := res.Session
	if s.Status != apitypes.SessionDetached || s.LastError == nil || s.LastError.Code != apitypes.ErrAgentCrashed {
		t.Errorf("会话 = %+v", s)
	}
	h.flushEvents()
	stderr := eventsOf(h.events(sid), events.AgentStderr, turn.ID)
	if len(stderr) == 0 || !strings.Contains(string(stderr[0].Data), "crash scenario") {
		t.Errorf("agent.stderr 事件 = %+v", stderr)
	}

	next := h.turnWait(sid, "after crash")
	if next.Turn.Status != apitypes.TurnSucceeded || deref(next.Turn.ResultText) != "after crash" {
		t.Fatalf("续接后的轮次 = %+v", next.Turn)
	}
	if next.Session.Status != apitypes.SessionReady || next.Session.LastError != nil || deref(next.Session.ACPSessionID) != acpID {
		t.Errorf("续接后的会话 = %+v", next.Session)
	}
	resumes := callsFor(h.mockCalls("session/resume"), acpID)
	if len(resumes) != 1 || !strings.Contains(string(resumes[0].Params), `"mcpServers":[]`) || strings.Contains(string(resumes[0].Params), "_meta") {
		t.Fatalf("session/resume 调用 = %+v", resumes)
	}
	if n := len(h.mockCalls("session/load")); n != 0 {
		t.Errorf("支持 resume 时不应 load，load 了 %d 次", n)
	}
	// 续接后在新进程里再设置一次 plan 模式。
	modes := callsFor(h.mockCalls("session/set_mode"), acpID)
	if len(modes) != 2 || modes[1].PID != resumes[0].PID || !strings.Contains(string(modes[1].Params), `"modeId":"plan"`) {
		t.Errorf("续接后应重新应用权限档映射：%+v", modes)
	}
}

// 关掉 resume 后走 load，并断言 load 回放的内容没有写进事件表。
func TestSessionLoadWhenResumeDisabled(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{MockEnv: map[string]string{"SNW_MOCK_NO_RESUME": "1"}, Config: limits("idle_timeout", "1s")})
	first := h.createWait(h.sessionBody("mock", "workspace-write", "remember this"))
	sid, acpID := first.Session.ID, deref(first.Session.ACPSessionID)
	h.waitSessionStatus(sid, apitypes.SessionDetached)
	h.flushEvents()
	before := h.events(sid)
	lastSeq := before[len(before)-1].Seq

	second := h.turnWait(sid, "and now this")
	if second.Turn.Status != apitypes.TurnSucceeded || deref(second.Turn.ResultText) != "and now this" {
		t.Fatalf("load 后的轮次 = %+v", second.Turn)
	}
	if deref(second.Session.ACPSessionID) != acpID {
		t.Errorf("ACP 会话变了")
	}
	loads := callsFor(h.mockCalls("session/load"), acpID)
	if len(loads) != 1 || !strings.Contains(string(loads[0].Params), `"mcpServers":[]`) {
		t.Fatalf("session/load 调用 = %+v", loads)
	}
	if n := len(h.mockCalls("session/resume")); n != 0 {
		t.Errorf("关掉 resume 后不应调用 session/resume")
	}
	// load 之后也重新应用权限档映射（workspace-write → acceptEdits）。
	modes := callsFor(h.mockCalls("session/set_mode"), acpID)
	if len(modes) != 2 || modes[1].PID != loads[0].PID || !strings.Contains(string(modes[1].Params), `"modeId":"acceptEdits"`) {
		t.Errorf("load 后应重新应用权限档映射：%+v", modes)
	}
	h.flushEvents()
	after := h.events(sid)
	var added []apitypes.Event
	for _, ev := range after {
		if ev.Seq > lastSeq {
			added = append(added, ev)
		}
	}
	// 新增的事件都属于第二轮；回放的历史（第一轮的 user_message_chunk 和回答）不在表里。
	for _, ev := range added {
		if deref(ev.TurnID) != second.Turn.ID {
			t.Errorf("load 之后出现了不属于第二轮的事件：%s %s", ev.Type, ev.Data)
		}
		if kind, _ := updateKind(ev); kind == "user_message_chunk" {
			t.Errorf("回放的 user_message_chunk 被写进了事件表：%s", ev.Data)
		}
	}
	updatesBefore := len(eventsOf(before, events.AgentUpdate, "*"))
	updatesAfter := len(eventsOf(after, events.AgentUpdate, "*"))
	if updatesAfter-updatesBefore != len(eventsOf(after, events.AgentUpdate, second.Turn.ID)) {
		t.Errorf("load 回放让 agent.update 事件变多了：%d → %d", updatesBefore, updatesAfter)
	}
}

// resume 和 load 都关掉时，detached 会话追问返回 409 resume_unsupported。
func TestSessionResumeUnsupported(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{
		MockEnv: map[string]string{"SNW_MOCK_NO_RESUME": "1", "SNW_MOCK_NO_LOAD": "1"},
		Config:  limits("idle_timeout", "1s"),
	})
	first := h.createWait(h.sessionBody("mock", "", "hello"))
	sid := first.Session.ID
	h.waitSessionStatus(sid, apitypes.SessionDetached)
	p := h.problem("POST", "/api/sessions/"+sid+"/turns", map[string]any{"prompt": "again"}, http.StatusConflict, apitypes.CodeResumeUnsupported)
	if !strings.Contains(p.Detail, "resume") {
		t.Errorf("detail = %q", p.Detail)
	}
	if d := h.detail(sid); d.Session.TurnCount != 1 {
		t.Errorf("被拒绝的追问不应写入轮次：turn_count = %d", d.Session.TurnCount)
	}
}

// ask 下 edit-in：允许后文件被写入。
func TestSessionAskEditInAllow(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "ask", "scenario:edit-in"))
	sid := res.Session.ID
	if res.Turn.Status != apitypes.TurnAwaitingApproval || len(res.PendingPermissions) != 1 || res.Session.PendingPermissions != 1 {
		t.Fatalf("应停在等待审批：%+v", res)
	}
	p := res.PendingPermissions[0]
	if p.Status != apitypes.PermissionPending || p.ExpiresAt == nil || p.DecidedBy != nil || p.TurnID != res.Turn.ID {
		t.Errorf("审批 = %+v", p)
	}
	var tc struct {
		Kind      string `json:"kind"`
		Locations []struct {
			Path string `json:"path"`
		} `json:"locations"`
	}
	json.Unmarshal(p.ToolCall, &tc)
	file := filepath.Join(h.srv.Workspace, "mock.txt")
	if tc.Kind != "edit" || len(tc.Locations) != 1 || tc.Locations[0].Path != file {
		t.Errorf("tool_call = %s", p.ToolCall)
	}
	allow := optionOfKind(t, p, "allow_once")
	decided := h.decide(sid, p.ID, allow)
	if decided.Status != apitypes.PermissionResolved || deref(decided.DecidedBy) != apitypes.DecidedByUser || deref(decided.DecisionOptionID) != allow {
		t.Errorf("回复后的审批 = %+v", decided)
	}
	turn := h.waitFinished(sid, res.Turn.ID)
	if turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != fmt.Sprintf("edit-in: allowed (%s); wrote %s", allow, file) {
		t.Errorf("轮次 = %+v", turn)
	}
	data, err := os.ReadFile(file)
	if err != nil || string(data) != "written by snw-mock-agent\n" {
		t.Errorf("文件内容 = %q, %v", data, err)
	}
	// 已经不是 pending：409。
	h.problem("POST", "/api/sessions/"+sid+"/permissions/"+p.ID, map[string]any{"optionId": allow}, http.StatusConflict, apitypes.CodePermissionNotPending)
	if d := h.detail(sid); len(d.PendingPermissions) != 0 || d.Session.PendingPermissions != 0 {
		t.Errorf("回复后不应还有待审批：%+v", d.PendingPermissions)
	}
}

// ask 下 edit-in：拒绝后文件不变。
func TestSessionAskEditInReject(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "ask", "scenario:edit-in"))
	sid := res.Session.ID
	if len(res.PendingPermissions) != 1 {
		t.Fatalf("应有一个待审批：%+v", res)
	}
	p := res.PendingPermissions[0]
	// 不是这个审批的选项：400。
	h.problem("POST", "/api/sessions/"+sid+"/permissions/"+p.ID, map[string]any{"optionId": "nope"}, http.StatusBadRequest, apitypes.CodeInvalidRequest)
	reject := optionOfKind(t, p, "reject_once")
	h.decide(sid, p.ID, reject)
	turn := h.waitFinished(sid, res.Turn.ID)
	if turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != "edit-in: rejected ("+reject+")" {
		t.Errorf("轮次 = %+v", turn)
	}
	if _, err := os.Stat(filepath.Join(h.srv.Workspace, "mock.txt")); !os.IsNotExist(err) {
		t.Errorf("拒绝后不应写文件：%v", err)
	}
}

// ask 下 edit-in：超时按拒绝处理，decided_by 为 timeout。
func TestSessionAskEditInTimeout(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: limits("approval_timeout", "1s")})
	res := h.createWait(h.sessionBody("mock", "ask", "scenario:edit-in"))
	sid := res.Session.ID
	if len(res.PendingPermissions) != 1 {
		t.Fatalf("应有一个待审批：%+v", res)
	}
	p := res.PendingPermissions[0]
	turn := h.waitFinished(sid, res.Turn.ID)
	reject := optionOfKind(t, p, "reject_once")
	if turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != "edit-in: rejected ("+reject+")" {
		t.Errorf("轮次 = %+v", turn)
	}
	h.flushEvents()
	resolved := eventsOf(h.events(sid), events.PermissionResolved, res.Turn.ID)
	if len(resolved) != 1 {
		t.Fatalf("permission.resolved = %+v", resolved)
	}
	var got apitypes.Permission
	json.Unmarshal(resolved[0].Data, &got)
	if got.Status != apitypes.PermissionExpired || deref(got.DecidedBy) != apitypes.DecidedByTimeout || deref(got.DecisionOptionID) != reject {
		t.Errorf("超时后的审批 = %+v", got)
	}
	if _, err := os.Stat(filepath.Join(h.srv.Workspace, "mock.txt")); !os.IsNotExist(err) {
		t.Errorf("超时后不应写文件")
	}
	h.problem("POST", "/api/sessions/"+sid+"/permissions/"+p.ID, map[string]any{"optionId": reject}, http.StatusConflict, apitypes.CodePermissionNotPending)
}

// burst 场景的 100 个片段被合并，拼接后的文本完整。
func TestSessionBurstMerged(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "", "scenario:burst"))
	var want strings.Builder
	for i := range 100 {
		fmt.Fprintf(&want, "[%03d]", i)
	}
	if res.Turn.Status != apitypes.TurnSucceeded || deref(res.Turn.ResultText) != want.String() {
		t.Fatalf("result_text = %q", deref(res.Turn.ResultText))
	}
	h.flushEvents()
	var chunks []string
	for _, ev := range eventsOf(h.events(res.Session.ID), events.AgentUpdate, res.Turn.ID) {
		if kind, text := updateKind(ev); kind == "agent_message_chunk" {
			chunks = append(chunks, text)
		}
	}
	if len(chunks) == 0 || len(chunks) >= 100 {
		t.Errorf("100 个片段应被合并成更少的事件，实际 %d 个", len(chunks))
	}
	if strings.Join(chunks, "") != want.String() {
		t.Errorf("事件里的片段拼起来不完整：%q", strings.Join(chunks, ""))
	}
}

// env 场景只看到白名单内的变量名（不并行：用 t.Setenv 放几个不在白名单里的变量）。
func TestSessionEnvWhitelist(t *testing.T) {
	t.Setenv("SNW_T7_NOT_ALLOWED", "secret-value")
	t.Setenv("OPENAI_API_KEY", "sk-test")
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "", "scenario:env"))
	if res.Turn.Status != apitypes.TurnSucceeded {
		t.Fatalf("轮次 = %+v", res.Turn)
	}
	names := strings.Split(deref(res.Turn.ResultText), "\n")
	allowed := map[string]bool{"SNW_MOCK_STATE_DIR": true}
	for _, n := range h.srv.App.Config.AgentEnv.Allow {
		allowed[n] = true
	}
	for _, n := range names {
		if !allowed[n] {
			t.Errorf("执行器看到了白名单之外的变量 %s", n)
		}
	}
	for _, want := range []string{"HOME", "PATH", "SNW_MOCK_STATE_DIR"} {
		if !slices.Contains(names, want) {
			t.Errorf("执行器应看到 %s：%v", want, names)
		}
	}
	if strings.Contains(deref(res.Turn.ResultText), "secret-value") {
		t.Errorf("env 场景不应输出取值")
	}
}

// session/new 的 mcpServers 为空数组，cwd 为工作区；initialize 的参数符合 §10。
func TestSessionNewSessionEmptyMCPServers(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	h.createWait(h.sessionBody("mock", "", "hi"))
	// 能力探测也在 probe-workspace 下调用 session/new；只看会话自己的那次。
	var mine []map[string]any
	for _, c := range h.mockCalls("session/new") {
		var p map[string]any
		json.Unmarshal(c.Params, &p)
		if p["cwd"] == h.srv.Workspace {
			mine = append(mine, p)
		}
	}
	if len(mine) != 1 {
		t.Fatalf("工作区下的 session/new = %+v", mine)
	}
	servers, ok := mine[0]["mcpServers"].([]any)
	if !ok || len(servers) != 0 {
		t.Errorf("mcpServers 应为空数组：%#v", mine[0]["mcpServers"])
	}
	if _, ok := mine[0]["_meta"]; ok {
		t.Errorf("注册表没有 session_meta 时不应发送 _meta：%v", mine[0])
	}
	inits := h.mockCalls("initialize")
	if len(inits) == 0 {
		t.Fatal("没有 initialize 调用")
	}
	var p any
	json.Unmarshal(inits[0].Params, &p)
	got, _ := json.Marshal(p)
	want := `{"clientCapabilities":{"fs":{"readTextFile":true,"writeTextFile":true},"terminal":false},"clientInfo":{"name":"sn-workbench","version":"test"},"protocolVersion":1}`
	if string(got) != want {
		t.Errorf("initialize 参数 = %s", got)
	}
}

// 空闲回收后续接。
func TestSessionIdleReclaimThenResume(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: limits("idle_timeout", "1s")})
	first := h.createWait(h.sessionBody("mock", "", "before idle"))
	sid, acpID := first.Session.ID, deref(first.Session.ACPSessionID)
	pid := callsFor(h.mockCalls("session/prompt"), acpID)[0].PID
	s := h.waitSessionStatus(sid, apitypes.SessionDetached)
	if s.LastError != nil {
		t.Errorf("空闲回收不是错误：%+v", s.LastError)
	}
	deadline := time.Now().Add(15 * time.Second)
	for alive(pid) && time.Now().Before(deadline) {
		time.Sleep(50 * time.Millisecond)
	}
	if alive(pid) {
		t.Errorf("回收后进程 %d 还在", pid)
	}
	if closes := callsFor(h.mockCalls("session/close"), acpID); len(closes) != 1 {
		t.Errorf("回收时应先发 session/close：%+v", closes)
	}
	next := h.turnWait(sid, "after idle")
	if next.Turn.Status != apitypes.TurnSucceeded || deref(next.Session.ACPSessionID) != acpID {
		t.Fatalf("续接后 = %+v", next)
	}
	if resumes := callsFor(h.mockCalls("session/resume"), acpID); len(resumes) != 1 {
		t.Errorf("应用 session/resume 续接：%+v", resumes)
	}
	h.flushEvents()
	var statuses []string
	for _, ev := range eventsOf(h.events(sid), events.SessionStatus, "*") {
		var v apitypes.Session
		json.Unmarshal(ev.Data, &v)
		statuses = append(statuses, v.Status)
	}
	want := []string{"ready", "busy", "ready", "detached", "starting", "ready", "busy", "ready"}
	if !slices.Equal(statuses, want) {
		t.Errorf("session.status 序列 = %v，期望 %v", statuses, want)
	}
}

// SSE 用 Last-Event-ID 续传，不丢不重。
func TestSessionSSEResume(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createAsync(h.sessionBody("mock", "", "scenario:slow 1500"))
	sid, tid := res.Session.ID, res.Turn.ID
	path := "/api/sessions/" + sid + "/events"

	var seqs []int64
	collect := func(resp *http.Response, stop func(apitypes.Event) bool) {
		defer resp.Body.Close()
		readSSE(resp.Body, func(ev sseEvent) bool {
			if ev.Event == events.StreamPing {
				return true
			}
			var e apitypes.Event
			sseData(t, ev, &e)
			if strconv.FormatInt(e.Seq, 10) != ev.ID {
				t.Errorf("SSE id %s 和事件 seq %d 不一致", ev.ID, e.Seq)
			}
			seqs = append(seqs, e.Seq)
			return !stop(e)
		})
	}
	// 第一段：读到 3 个 agent.update 就断开。
	updates := 0
	collect(h.openSSE("GET", path, nil), func(e apitypes.Event) bool {
		if e.Type == events.AgentUpdate {
			updates++
		}
		if e.Type == events.TurnFinished {
			t.Fatalf("轮次在读到 3 个 update 之前就结束了：%s", e.Data)
		}
		return updates >= 3
	})
	if len(seqs) == 0 {
		t.Fatal("第一段没有读到事件")
	}
	last := seqs[len(seqs)-1]
	// 第二段：用 Last-Event-ID 续传，读到这一轮结束。
	collect(h.openSSE("GET", path, nil, "Last-Event-ID", strconv.FormatInt(last, 10)), func(e apitypes.Event) bool {
		return e.Type == events.TurnFinished && deref(e.TurnID) == tid
	})
	h.flushEvents()
	var want []int64
	for _, ev := range h.events(sid) {
		want = append(want, ev.Seq)
		if ev.Type == events.TurnFinished && deref(ev.TurnID) == tid {
			break
		}
	}
	if !slices.Equal(seqs, want) {
		t.Errorf("续传后的事件序列 = %v\n期望 = %v", seqs, want)
	}

	// ?after= 也可以续传；?turn= 在该轮结束后发 end。
	var got []string
	resp := h.openSSE("GET", fmt.Sprintf("%s?turn=%s&after=%d", path, tid, last), nil)
	readSSE(resp.Body, func(ev sseEvent) bool {
		got = append(got, ev.Event)
		if ev.Event == events.StreamEnd {
			var env apitypes.StreamEnvelope
			sseData(t, ev, &env)
			if env.Turn.ID != tid || env.Turn.Status != apitypes.TurnSucceeded || ev.ID != "" {
				t.Errorf("end 事件 = %+v", env)
			}
		}
		return ev.Event != events.StreamEnd
	})
	resp.Body.Close()
	if len(got) < 2 || got[len(got)-1] != events.StreamEnd || got[len(got)-2] != events.TurnFinished {
		t.Errorf("?turn= 的事件 = %v", got)
	}
	// 轮次已经结束且续传位置之后没有它的事件：直接发 end。
	resp = h.openSSE("GET", fmt.Sprintf("%s?turn=%s", path, tid), nil, "Last-Event-ID", strconv.FormatInt(want[len(want)-1], 10))
	got = nil
	readSSE(resp.Body, func(ev sseEvent) bool { got = append(got, ev.Event); return true })
	resp.Body.Close()
	if !slices.Equal(got, []string{events.StreamEnd}) {
		t.Errorf("已结束轮次的续传 = %v", got)
	}
	// 不存在的轮次：404。
	h.problem("GET", path+"?turn=trn_nope", nil, http.StatusNotFound, apitypes.CodeNotFound)
}

// JSON 事件分页：after、limit、turn 和 next_after。
func TestSessionEventsPaging(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "", "one two three four five six"))
	h.flushEvents()
	all := h.events(res.Session.ID)
	if len(all) < 5 || all[0].Type != events.SessionCreated || all[0].TurnID != nil {
		t.Fatalf("事件 = %+v", all)
	}
	var page apitypes.EventPage
	h.call("GET", "/api/sessions/"+res.Session.ID+"/events?limit=2", nil, http.StatusOK, &page)
	if len(page.Events) != 2 || page.NextAfter != page.Events[1].Seq {
		t.Errorf("第一页 = %+v", page)
	}
	h.call("GET", fmt.Sprintf("/api/sessions/%s/events?after=%d", res.Session.ID, all[len(all)-1].Seq), nil, http.StatusOK, &page)
	if len(page.Events) != 0 || page.NextAfter != all[len(all)-1].Seq {
		t.Errorf("最后一页之后 = %+v", page)
	}
	h.call("GET", "/api/sessions/"+res.Session.ID+"/events?turn="+res.Turn.ID, nil, http.StatusOK, &page)
	if len(page.Events) == 0 {
		t.Error("?turn= 没有返回事件")
	}
	for _, ev := range page.Events {
		if deref(ev.TurnID) != res.Turn.ID {
			t.Errorf("?turn= 返回了别的轮次的事件：%+v", ev)
		}
	}
	h.problem("GET", "/api/sessions/"+res.Session.ID+"/events?after=-1", nil, http.StatusBadRequest, apitypes.CodeInvalidRequest)
	h.problem("GET", "/api/sessions/ses_nope/events", nil, http.StatusNotFound, apitypes.CodeNotFound)
}

// 执行器对 prompt 回复 JSON-RPC 错误：轮次 failed、agent_error，会话保持 ready。
func TestSessionAgentError(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "", "scenario:error"))
	if res.Turn.Status != apitypes.TurnFailed || res.Turn.Error == nil || res.Turn.Error.Code != apitypes.ErrAgentError {
		t.Fatalf("轮次 = %+v", res.Turn)
	}
	if !strings.Contains(res.Turn.Error.Message, "snw-mock-agent error scenario") {
		t.Errorf("错误信息 = %q", res.Turn.Error.Message)
	}
	if res.Session.Status != apitypes.SessionReady {
		t.Errorf("会话 = %+v", res.Session)
	}
}
