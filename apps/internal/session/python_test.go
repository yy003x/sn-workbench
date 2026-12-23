//go:build unix

package session_test

import (
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"sn-workbench/apps/internal/apitypes"
)

// Python example：echo，追问复用同一个 ACP 会话。
func TestSessionPyExampleEcho(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("pyexample", "", "hello from python"))
	turn := res.Turn
	if turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != "hello from python" || deref(turn.StopReason) != "end_turn" {
		t.Fatalf("轮次 = %+v", turn)
	}
	if string(turn.Usage) == "" || !strings.Contains(string(turn.Usage), "3") {
		t.Errorf("usage = %s", turn.Usage)
	}
	if res.Session.Status != apitypes.SessionReady || !strings.HasPrefix(deref(res.Session.ACPSessionID), "example-") {
		t.Errorf("会话 = %+v", res.Session)
	}
	next := h.turnWait(res.Session.ID, "again")
	if next.Turn.Status != apitypes.TurnSucceeded || deref(next.Turn.ResultText) != "again" ||
		deref(next.Session.ACPSessionID) != deref(res.Session.ACPSessionID) {
		t.Errorf("追问 = %+v / %+v", next.Turn, next.Session)
	}
}

// Python example：ask 下的 edit-in，允许后文件被写入。
func TestSessionPyExampleAskEditInAllow(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("pyexample", "ask", "scenario:edit-in"))
	if res.Turn.Status != apitypes.TurnAwaitingApproval || len(res.PendingPermissions) != 1 {
		t.Fatalf("应停在等待审批：%+v", res)
	}
	p := res.PendingPermissions[0]
	file := filepath.Join(h.srv.Workspace, "example.txt")
	if !strings.Contains(string(p.ToolCall), file) {
		t.Errorf("tool_call 应带上文件位置：%s", p.ToolCall)
	}
	h.decide(res.Session.ID, p.ID, optionOfKind(t, p, "allow_once"))
	turn := h.waitFinished(res.Session.ID, res.Turn.ID)
	if turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != "wrote "+file {
		t.Fatalf("轮次 = %+v", turn)
	}
	if data, err := os.ReadFile(file); err != nil || string(data) != "written by snw-example-agent\n" {
		t.Errorf("文件内容 = %q, %v", data, err)
	}
}

// Python example：ask 下的 edit-in，拒绝后文件不变。
func TestSessionPyExampleAskEditInReject(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("pyexample", "ask", "scenario:edit-in"))
	if len(res.PendingPermissions) != 1 {
		t.Fatalf("应有一个待审批：%+v", res)
	}
	p := res.PendingPermissions[0]
	decided := h.decide(res.Session.ID, p.ID, optionOfKind(t, p, "reject_once"))
	if decided.Status != apitypes.PermissionResolved || deref(decided.DecidedBy) != apitypes.DecidedByUser {
		t.Errorf("审批 = %+v", decided)
	}
	turn := h.waitFinished(res.Session.ID, res.Turn.ID)
	if turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != "permission rejected (reject_once); example.txt was not changed" {
		t.Fatalf("轮次 = %+v", turn)
	}
	if _, err := os.Stat(filepath.Join(h.srv.Workspace, "example.txt")); !os.IsNotExist(err) {
		t.Errorf("拒绝后不应写文件：%v", err)
	}
}

// Python example：取消 slow。
func TestSessionPyExampleCancelSlow(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createAsync(h.sessionBody("pyexample", "", "scenario:slow"))
	sid := res.Session.ID
	h.waitTurn(sid, res.Turn.ID, "输出第一个片段", func(apitypes.Turn) bool {
		h.flushEvents()
		for _, ev := range eventsOf(h.events(sid), "agent.update", res.Turn.ID) {
			if _, text := updateKind(ev); strings.HasPrefix(text, "slow 1/") {
				return true
			}
		}
		return false
	})
	if got := h.cancel(sid, ""); len(got) != 1 || got[0] != res.Turn.ID {
		t.Fatalf("canceled_turns = %v", got)
	}
	turn := h.turn(sid, res.Turn.ID)
	if turn.Status != apitypes.TurnCanceled || deref(turn.StopReason) != "cancelled" || !strings.HasPrefix(deref(turn.ResultText), "slow 1/") {
		t.Errorf("轮次 = %+v", turn)
	}
	if s := h.detail(sid).Session; s.Status != apitypes.SessionReady {
		t.Errorf("取消后会话 = %+v", s)
	}
	if next := h.turnWait(sid, "after cancel"); next.Turn.Status != apitypes.TurnSucceeded {
		t.Errorf("取消后追问 = %+v", next.Turn)
	}
}

// Python example 不支持 resume 和 load：会话变成 detached 后追问返回 409 resume_unsupported。
func TestSessionPyExampleDetachedResumeUnsupported(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: limits("idle_timeout", "1s")})
	res := h.createWait(h.sessionBody("pyexample", "", "hello"))
	h.waitSessionStatus(res.Session.ID, apitypes.SessionDetached)
	p := h.problem("POST", "/api/sessions/"+res.Session.ID+"/turns", map[string]any{"prompt": "again"}, http.StatusConflict, apitypes.CodeResumeUnsupported)
	if !strings.Contains(p.Detail, "pyexample") {
		t.Errorf("detail = %q", p.Detail)
	}
	if d := h.detail(res.Session.ID); len(d.Turns) != 1 || d.Session.Status != apitypes.SessionDetached {
		t.Errorf("409 后不应留下轮次：%+v", d)
	}
}
