//go:build unix

package session_test

import (
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"testing"
	"time"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/store"
)

// purge 用 DELETE ?purge=true 删除会话，期望 200，返回删除前的会话。
func (h *harness) purge(sessionID string) apitypes.Session {
	h.t.Helper()
	var s apitypes.Session
	h.call("DELETE", "/api/sessions/"+sessionID+"?purge=true", nil, http.StatusOK, &s)
	return s
}

// requireGone 检查会话的记录和 stderr 日志都已删除，接口一律返回 404。
func (h *harness) requireGone(sid, turnID string) {
	h.t.Helper()
	ctx := h.t.Context()
	db := h.srv.App.Store
	h.flushEvents() // 删除之后不应再有这个会话的事件写进库
	if _, err := db.GetSession(ctx, sid); !errors.Is(err, store.ErrNotFound) {
		h.t.Errorf("会话应已删除：%v", err)
	}
	if turns, err := db.ListTurns(ctx, sid, 100); err != nil || len(turns) != 0 {
		h.t.Errorf("轮次应已删除：%d 条，%v", len(turns), err)
	}
	if evs, err := db.ListEvents(ctx, store.EventQuery{SessionID: sid, Limit: 100}); err != nil || len(evs) != 0 {
		h.t.Errorf("事件应已删除：%d 条，%v", len(evs), err)
	}
	if perms, err := db.ListPermissions(ctx, store.PermissionQuery{SessionID: sid}); err != nil || len(perms) != 0 {
		h.t.Errorf("审批记录应已删除：%d 条，%v", len(perms), err)
	}
	procs, err := db.ListProcesses(ctx)
	if err != nil {
		h.t.Fatal(err)
	}
	for _, p := range procs {
		if p.SessionID == sid {
			h.t.Errorf("进程记录应已删除：%+v", p)
		}
	}
	if _, err := os.Stat(filepath.Join(h.srv.DataDir, "logs", "sessions", sid+".stderr.log")); !errors.Is(err, os.ErrNotExist) {
		h.t.Errorf("stderr 日志应已删除：%v", err)
	}
	base := "/api/sessions/" + sid
	h.problem("GET", base, nil, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("GET", base+"/events", nil, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("GET", base+"/turns/"+turnID, nil, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("POST", base+"/turns", map[string]any{"prompt": "x"}, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("PATCH", base, map[string]any{"title": "x"}, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("DELETE", base, nil, http.StatusNotFound, apitypes.CodeNotFound)
	h.problem("DELETE", base+"?purge=true", nil, http.StatusNotFound, apitypes.CodeNotFound)
	var list apitypes.SessionList
	h.call("GET", "/api/sessions?limit=500", nil, http.StatusOK, &list)
	for _, s := range list.Sessions {
		if s.ID == sid {
			h.t.Errorf("会话列表里还有已删除的会话：%+v", s)
		}
	}
}

// DELETE ?purge=true：轮次、事件、审批记录和 stderr 日志一起删除，订阅这个会话的事件流随之结束；
// 不带 purge 的 DELETE 仍然只关闭会话。
func TestSessionPurge(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "ask", "scenario:edit-in"))
	sid := res.Session.ID
	if len(res.PendingPermissions) != 1 {
		t.Fatalf("应停在等待审批：%+v", res)
	}
	p := res.PendingPermissions[0]
	h.decide(sid, p.ID, optionOfKind(t, p, "allow_once"))
	h.waitFinished(sid, res.Turn.ID)
	kept := h.createWait(h.sessionBody("mock", "", "keep me"))
	stderrLog := filepath.Join(h.srv.DataDir, "logs", "sessions", sid+".stderr.log")
	if _, err := os.Stat(stderrLog); err != nil {
		t.Fatalf("执行器的 stderr 日志应存在：%v", err)
	}

	// 订阅会话的事件流：补发完历史之后停在等实时事件。
	stream := h.openSSE("GET", "/api/sessions/"+sid+"/events", nil)
	defer stream.Body.Close()
	ended := make(chan error, 1)
	go func() {
		_, err := io.Copy(io.Discard, stream.Body)
		ended <- err
	}()

	s := h.purge(sid)
	if s.ID != sid || s.Status != apitypes.SessionClosed || s.ClosedAt == nil || s.TurnCount != 1 {
		t.Errorf("purge 返回 = %+v", s)
	}
	select {
	case err := <-ended:
		if err != nil {
			t.Errorf("事件流应正常结束：%v", err)
		}
	case <-time.After(10 * time.Second):
		t.Error("删除会话后事件流没有结束")
	}
	h.requireGone(sid, res.Turn.ID)

	// 别的会话不受影响；不带 purge 的 DELETE 只关闭，历史保留。
	var closed apitypes.Session
	h.call("DELETE", "/api/sessions/"+kept.Session.ID, nil, http.StatusOK, &closed)
	if closed.Status != apitypes.SessionClosed {
		t.Errorf("DELETE 后 = %+v", closed)
	}
	if d := h.detail(kept.Session.ID); len(d.Turns) != 1 || len(h.events(kept.Session.ID)) == 0 {
		t.Errorf("没有删除的会话应保留历史：%+v", d)
	}
	if _, err := os.Stat(filepath.Join(h.srv.DataDir, "logs", "sessions", kept.Session.ID+".stderr.log")); err != nil {
		t.Errorf("没有删除的会话应保留 stderr 日志：%v", err)
	}
}

// 删除运行中的会话：先取消运行中和排队中的轮次、结束执行器进程，再删除；正在 ?wait=1 等待的请求得到 200 或 404，不是 500。
func TestSessionPurgeRunning(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createAsync(h.sessionBody("mock", "", "scenario:slow"))
	sid := res.Session.ID
	h.waitTurnStatus(sid, res.Turn.ID, apitypes.TurnRunning)
	queued := h.turnAsync(sid, "queued")
	pid := h.mockPID(deref(h.detail(sid).Session.ACPSessionID))
	waiting := make(chan int, 1)
	go func() {
		resp, _ := h.request("POST", "/api/sessions/"+sid+"/turns?wait=1", map[string]any{"prompt": "waiting"})
		waiting <- resp.StatusCode
	}()
	// 等第三轮排进队列，wait 请求开始等待。
	deadline := time.Now().Add(waitTimeout)
	for h.detail(sid).Session.TurnCount < 3 && time.Now().Before(deadline) {
		time.Sleep(20 * time.Millisecond)
	}

	h.purge(sid)
	if alive(pid) {
		t.Errorf("删除后执行器进程 %d 还在", pid)
	}
	select {
	case code := <-waiting:
		if code != http.StatusOK && code != http.StatusNotFound {
			t.Errorf("删除时正在等待的请求得到 %d", code)
		}
	case <-time.After(waitTimeout):
		t.Fatal("删除后正在等待的请求没有返回")
	}
	h.requireGone(sid, queued.Turn.ID)
}

// 空闲回收在后台结束进程：紧接着删除时，等进程结束、进程记录删除后才返回。
func TestSessionPurgeAfterIdleReclaim(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: limits("idle_timeout", "1s")})
	res := h.createWait(h.sessionBody("mock", "", "before idle"))
	sid := res.Session.ID
	pid := callsFor(h.mockCalls("session/prompt"), deref(res.Session.ACPSessionID))[0].PID
	h.waitSessionStatus(sid, apitypes.SessionDetached)
	h.purge(sid)
	if alive(pid) {
		t.Errorf("删除返回时执行器进程 %d 还在", pid)
	}
	h.requireGone(sid, res.Turn.ID)
}
