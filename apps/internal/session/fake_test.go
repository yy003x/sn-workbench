//go:build unix

package session_test

import (
	"encoding/json"
	"net/http"
	"strings"
	"testing"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
)

// newFakeHarness 启动一个注册表只有假执行器（fake、fake-load）的服务。
func newFakeHarness(t *testing.T, config map[string]any) (*harness, string) {
	t.Helper()
	registry, log := fakeRegistry(t)
	return newHarness(t, harnessOptions{Config: merge(config, map[string]any{"agents_file": registry})}), log
}

// configCalls 返回 set_config_option 的 configId=value 序列。
func configCalls(t *testing.T, calls []fakeCall) []string {
	t.Helper()
	var out []string
	for _, c := range calls {
		var p struct {
			ConfigID string `json:"configId"`
			Value    any    `json:"value"`
		}
		json.Unmarshal(c.Params, &p)
		switch c.Method {
		case "session/set_config_option":
			out = append(out, p.ConfigID+"="+toString(p.Value))
		case "session/set_mode":
			var m struct {
				ModeID string `json:"modeId"`
			}
			json.Unmarshal(c.Params, &m)
			out = append(out, "mode:"+m.ModeID)
		default:
			out = append(out, c.Method)
		}
	}
	return out
}

func toString(v any) string {
	if s, ok := v.(string); ok {
		return s
	}
	data, _ := json.Marshal(v)
	return string(data)
}

// 注册表的 session_meta 作为 _meta 发给 session/new 和 session/resume；权限档映射可以没有 acp_mode；
// model 和 effort 按 category 找配置项（id 是 model_choice、reasoning_effort）；续接后重新应用全部设置。
func TestSessionFakeSessionMetaAndConfigByCategory(t *testing.T) {
	t.Parallel()
	h, log := newFakeHarness(t, limits("idle_timeout", "1s"))
	res := h.createWait(h.sessionBody("fake", "read-only", "hello", "model", "smart", "effort", "high"))
	sid := res.Session.ID
	if res.Turn.Status != apitypes.TurnSucceeded || deref(res.Turn.ResultText) != "fake: hello" {
		t.Fatalf("轮次 = %+v", res.Turn)
	}
	if deref(res.Session.Model) != "smart" || deref(res.Session.Effort) != "high" {
		t.Errorf("会话 = %+v", res.Session)
	}
	wantMeta := `{"claudeCode":{"options":{"allowDangerouslySkipPermissions":false}}}`
	var sessionNews []fakeCall
	for _, c := range fakeCalls(t, log, "session/new") {
		if strings.Contains(string(c.Params), h.srv.Workspace) {
			sessionNews = append(sessionNews, c)
		}
	}
	if len(sessionNews) != 1 {
		t.Fatalf("工作区下的 session/new = %+v", sessionNews)
	}
	var p struct {
		Meta json.RawMessage `json:"_meta"`
	}
	json.Unmarshal(sessionNews[0].Params, &p)
	if string(p.Meta) != wantMeta {
		t.Errorf("session/new 的 _meta = %s", p.Meta)
	}
	setup := []string{"session/new", "session/resume", "session/set_mode", "session/set_config_option"}
	got := configCalls(t, fakeCalls(t, log, setup...))
	// 探测的 session/new 在 probe-workspace 下，不带设置；只看会话自己的那段。
	got = got[len(got)-4:]
	want := []string{"session/new", "mode=plan", "model_choice=smart", "reasoning_effort=high"}
	if strings.Join(got, ",") != strings.Join(want, ",") {
		t.Errorf("会话开始时的设置 = %v，期望 %v", got, want)
	}

	// 空闲回收后续接：session/resume 也带 _meta，之后重新应用权限档映射、model 和 effort。
	h.waitSessionStatus(sid, apitypes.SessionDetached)
	next := h.turnWait(sid, "again")
	if next.Turn.Status != apitypes.TurnSucceeded {
		t.Fatalf("续接后的轮次 = %+v", next.Turn)
	}
	resumes := fakeCalls(t, log, "session/resume")
	if len(resumes) != 1 {
		t.Fatalf("session/resume = %+v", resumes)
	}
	json.Unmarshal(resumes[0].Params, &p)
	if string(p.Meta) != wantMeta {
		t.Errorf("session/resume 的 _meta = %s", p.Meta)
	}
	got = configCalls(t, fakeCalls(t, log, setup...))
	got = got[len(got)-4:]
	want = []string{"session/resume", "mode=plan", "model_choice=smart", "reasoning_effort=high"}
	if strings.Join(got, ",") != strings.Join(want, ",") {
		t.Errorf("续接后的设置 = %v，期望 %v", got, want)
	}

	// 探测也带 _meta；没有配置 session_meta 的 fake-load 都不带。
	for _, c := range fakeCalls(t, log, "session/new", "session/resume", "session/load") {
		has := strings.Contains(string(c.Params), `"_meta"`)
		if (c.Agent == "fake") != has {
			t.Errorf("%s 的 %s：_meta 出现 = %v，%s", c.Agent, c.Method, has, c.Params)
		}
	}

	// 取值不在探测到的选项里：400 invalid_option_value，detail 列出允许的取值。
	pr := h.problem("POST", "/api/sessions", h.sessionBody("fake", "", "x", "model", "turbo"), http.StatusBadRequest, apitypes.CodeInvalidOptionValue)
	if !strings.Contains(pr.Detail, "fast") || !strings.Contains(pr.Detail, "smart") {
		t.Errorf("detail 应列出允许的取值：%q", pr.Detail)
	}
	pr = h.problem("POST", "/api/sessions", h.sessionBody("fake", "", "x", "effort", "medium"), http.StatusBadRequest, apitypes.CodeInvalidOptionValue)
	if !strings.Contains(pr.Detail, "low") || !strings.Contains(pr.Detail, "high") {
		t.Errorf("detail 应列出允许的取值：%q", pr.Detail)
	}
}

// 权限档映射：只有 config（read-only）、只有 acp_mode（workspace-write）、两者都有（ask，先 set_mode 再
// set_config_option）。会话开始时和 PATCH 时都按映射应用。
func TestSessionFakeModeMapping(t *testing.T) {
	t.Parallel()
	h, log := newFakeHarness(t, nil)
	res := h.createWait(h.sessionBody("fake", "read-only", "hello"))
	sid := res.Session.ID
	setup := []string{"session/new", "session/set_mode", "session/set_config_option"}
	last := func(n int) string {
		got := configCalls(t, fakeCalls(t, log, setup...))
		return strings.Join(got[len(got)-n:], ",")
	}
	if got := last(2); got != "session/new,mode=plan" {
		t.Errorf("read-only 开始时的设置 = %s", got)
	}
	var s apitypes.Session
	h.call("PATCH", "/api/sessions/"+sid, map[string]any{"mode": "ask"}, http.StatusOK, &s)
	if got := last(3); got != "mode=plan,mode:auto,mode=build" {
		t.Errorf("切换到 ask 时的设置 = %s", got)
	}
	h.call("PATCH", "/api/sessions/"+sid, map[string]any{"mode": "workspace-write"}, http.StatusOK, &s)
	if got := last(3); got != "mode:auto,mode=build,mode:write" {
		t.Errorf("切换到 workspace-write 时的设置 = %s", got)
	}
	if s.Mode != "workspace-write" || s.Status != apitypes.SessionReady {
		t.Errorf("会话 = %+v", s)
	}
}

// 只支持 load 的执行器（像 Pi）：续接走 session/load（不带 _meta，因为注册表没有 session_meta），
// load 回放的内容不写事件，之后重新应用权限档映射（只有 acp_mode 的 workspace-write）。
func TestSessionFakeLoadReappliesMapping(t *testing.T) {
	t.Parallel()
	h, log := newFakeHarness(t, limits("idle_timeout", "1s"))
	res := h.createWait(h.sessionBody("fake-load", "workspace-write", "hello"))
	sid := res.Session.ID
	h.waitSessionStatus(sid, apitypes.SessionDetached)
	next := h.turnWait(sid, "again")
	if next.Turn.Status != apitypes.TurnSucceeded {
		t.Fatalf("load 后的轮次 = %+v", next.Turn)
	}
	loads := fakeCalls(t, log, "session/load")
	if len(loads) != 1 || strings.Contains(string(loads[0].Params), "_meta") {
		t.Fatalf("session/load = %+v", loads)
	}
	got := configCalls(t, fakeCalls(t, log, "session/new", "session/load", "session/set_mode", "session/set_config_option"))
	got = got[len(got)-2:]
	if strings.Join(got, ",") != "session/load,mode:write" {
		t.Errorf("load 后的设置 = %v", got)
	}
	h.flushEvents()
	for _, ev := range h.events(sid) {
		if strings.Contains(string(ev.Data), "replayed") {
			t.Errorf("load 回放的内容被写进了事件：%s", ev.Data)
		}
	}
}

// 客户端不认识的通知（auth/status_update）被忽略且不写事件；不认识的请求回复 -32601。
func TestSessionFakeUnknownMessages(t *testing.T) {
	t.Parallel()
	h, log := newFakeHarness(t, nil)
	res := h.createWait(h.sessionBody("fake", "", "unknown-request"))
	if res.Turn.Status != apitypes.TurnSucceeded || deref(res.Turn.ResultText) != "error -32601" {
		t.Fatalf("轮次 = %+v", res.Turn)
	}
	replies := fakeCalls(t, log, "x/unknown")
	if len(replies) != 1 || replies[0].Error == nil || replies[0].Error.Code != -32601 {
		t.Errorf("不认识的请求的回复 = %+v", replies)
	}
	h.flushEvents()
	for _, ev := range h.events(res.Session.ID) {
		if strings.Contains(string(ev.Data), "authenticated") || strings.Contains(string(ev.Data), "status_update") {
			t.Errorf("auth/status_update 不应写成事件：%s %s", ev.Type, ev.Data)
		}
	}
	if d := h.detail(res.Session.ID); d.Session.Status != apitypes.SessionReady {
		t.Errorf("会话 = %+v", d.Session)
	}
}

// 策略拒绝时按 kind 选拒绝选项（optionId 是 cancel）；执行器随后自己以 cancelled 结束，轮次记为
// failed / permission_rejected，而不是 canceled。
func TestSessionFakePolicyRejectByKind(t *testing.T) {
	t.Parallel()
	h, log := newFakeHarness(t, nil)
	res := h.createWait(h.sessionBody("fake", "read-only", "reject-me"))
	turn := res.Turn
	if turn.Status != apitypes.TurnFailed || turn.Error == nil || turn.Error.Code != apitypes.ErrPermissionRejected || deref(turn.StopReason) != "cancelled" {
		t.Fatalf("轮次 = %+v", turn)
	}
	replies := fakeCalls(t, log, "session/request_permission")
	if len(replies) != 1 || !strings.Contains(string(replies[0].Result), `"optionId":"cancel"`) {
		t.Fatalf("执行器收到的审批结果 = %+v", replies)
	}
	h.flushEvents()
	resolved := eventsOf(h.events(res.Session.ID), events.PermissionResolved, turn.ID)
	if len(resolved) != 1 {
		t.Fatalf("permission.resolved = %+v", resolved)
	}
	var p apitypes.Permission
	json.Unmarshal(resolved[0].Data, &p)
	if p.Status != apitypes.PermissionResolved || deref(p.DecidedBy) != apitypes.DecidedByPolicy || deref(p.DecisionOptionID) != "cancel" {
		t.Errorf("审批 = %+v", p)
	}
	if res.Session.Status != apitypes.SessionReady {
		t.Errorf("会话 = %+v", res.Session)
	}

	// workspace-write 下工作区内的 edit 由策略允许：按 kind 选 allow_once（optionId 是 approve）。
	allowed := h.createWait(h.sessionBody("fake", "workspace-write", "reject-me"))
	if allowed.Turn.Status != apitypes.TurnSucceeded || deref(allowed.Turn.ResultText) != "approved" {
		t.Errorf("策略允许时的轮次 = %+v", allowed.Turn)
	}
}

// 用户拒绝（选 kind 为 reject_once 的 cancel）后执行器以 cancelled 结束：failed / permission_rejected；
// 用户允许：succeeded。
func TestSessionFakeUserRejectThenAgentCancels(t *testing.T) {
	t.Parallel()
	h, _ := newFakeHarness(t, nil)
	res := h.createWait(h.sessionBody("fake", "ask", "reject-me"))
	sid := res.Session.ID
	if res.Turn.Status != apitypes.TurnAwaitingApproval || len(res.PendingPermissions) != 1 {
		t.Fatalf("应停在等待审批：%+v", res)
	}
	p := res.PendingPermissions[0]
	h.decide(sid, p.ID, optionOfKind(t, p, "reject_once"))
	turn := h.waitFinished(sid, res.Turn.ID)
	if turn.Status != apitypes.TurnFailed || turn.Error == nil || turn.Error.Code != apitypes.ErrPermissionRejected {
		t.Errorf("用户拒绝后的轮次 = %+v", turn)
	}

	again := h.turnWait(sid, "reject-me")
	p = again.PendingPermissions[0]
	h.decide(sid, p.ID, optionOfKind(t, p, "allow_once"))
	turn = h.waitFinished(sid, again.Turn.ID)
	if turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != "approved" {
		t.Errorf("用户允许后的轮次 = %+v", turn)
	}
}

// 审批超时按拒绝处理；执行器随后以 cancelled 结束：failed / permission_rejected。
func TestSessionFakeTimeoutThenAgentCancels(t *testing.T) {
	t.Parallel()
	h, log := newFakeHarness(t, limits("approval_timeout", "1s"))
	res := h.createWait(h.sessionBody("fake", "ask", "reject-me"))
	turn := h.waitFinished(res.Session.ID, res.Turn.ID)
	if turn.Status != apitypes.TurnFailed || turn.Error == nil || turn.Error.Code != apitypes.ErrPermissionRejected {
		t.Errorf("超时后的轮次 = %+v", turn)
	}
	replies := fakeCalls(t, log, "session/request_permission")
	if len(replies) != 1 || !strings.Contains(string(replies[0].Result), `"optionId":"cancel"`) {
		t.Errorf("超时应按 kind 回复拒绝选项：%+v", replies)
	}
}

// 服务没有取消、也没有被拒绝的审批，执行器却以 cancelled 结束：failed / agent_cancelled；
// 服务发起的取消仍记为 canceled。
func TestSessionFakeAgentCancelled(t *testing.T) {
	t.Parallel()
	h, log := newFakeHarness(t, nil)
	res := h.createWait(h.sessionBody("fake", "", "give-up"))
	if res.Turn.Status != apitypes.TurnFailed || res.Turn.Error == nil || res.Turn.Error.Code != apitypes.ErrAgentCancelled || deref(res.Turn.StopReason) != "cancelled" {
		t.Fatalf("轮次 = %+v", res.Turn)
	}
	sid := res.Session.ID
	running := h.turnAsync(sid, "wait-cancel")
	h.waitTurnStatus(sid, running.Turn.ID, apitypes.TurnRunning)
	if got := h.cancel(sid, ""); len(got) != 1 || got[0] != running.Turn.ID {
		t.Fatalf("canceled_turns = %v", got)
	}
	turn := h.turn(sid, running.Turn.ID)
	if turn.Status != apitypes.TurnCanceled || turn.Error != nil {
		t.Errorf("服务发起的取消 = %+v", turn)
	}
	if n := len(fakeCalls(t, log, "session/cancel")); n != 1 {
		t.Errorf("session/cancel 次数 = %d", n)
	}
}
