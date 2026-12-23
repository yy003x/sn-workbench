//go:build unix

package session_test

import (
	"context"
	"encoding/json"
	"net/http"
	"testing"
	"time"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
	"sn-workbench/apps/internal/store"
)

// 用临时数据目录模拟重启恢复（§10）：上次运行没来得及收尾（直接改库模拟），重启后
// running 和 awaiting_approval 的轮次变为 interrupted，pending 的审批 expired（shutdown），
// starting、ready、busy 的会话变为 detached，queued 的轮次按原顺序重新入队并用 resume 续接执行，
// 已关闭会话里排队的轮次被取消，processes 表里的残留记录被清理（进程不存在时不发信号）。
func TestSessionRestartRecovery(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	first := h.createWait(h.sessionBody("mock", "", "before restart"))
	sid, acpID := first.Session.ID, deref(first.Session.ACPSessionID)
	closed := h.createWait(h.sessionBody("mock", "", "to be closed"))
	h.call("DELETE", "/api/sessions/"+closed.Session.ID, nil, http.StatusOK, nil)
	h.srv.Stop(t)

	ctx := context.Background()
	db, err := store.Open(ctx, h.srv.Paths().DB)
	if err != nil {
		t.Fatal(err)
	}
	now := store.Now()
	const (
		running  = "trn_RECOVERRUNNING"
		awaiting = "trn_RECOVERAWAITING"
		queued1  = "trn_RECOVERQUEUED1"
		queued2  = "trn_RECOVERQUEUED2"
		orphan   = "trn_RECOVERORPHAN"
		perm     = "prm_RECOVERPENDING"
		starting = "ses_RECOVERSTARTING"
		waiting  = "ses_RECOVERWAITING"
	)
	err = db.Write(ctx, func(tx *store.Tx) error {
		s, err := tx.GetSession(ctx, sid)
		if err != nil {
			return err
		}
		s.Status = apitypes.SessionBusy
		if err := tx.UpdateSession(ctx, s); err != nil {
			return err
		}
		turns := []store.Turn{
			{ID: running, SessionID: sid, Prompt: "was running", Status: apitypes.TurnRunning, CreatedAt: now, StartedAt: now},
			{ID: queued1, SessionID: sid, Prompt: "queued one", Status: apitypes.TurnQueued, CreatedAt: now.Add(time.Millisecond)},
			{ID: queued2, SessionID: sid, Prompt: "queued two", Status: apitypes.TurnQueued, CreatedAt: now.Add(2 * time.Millisecond)},
			{ID: orphan, SessionID: closed.Session.ID, Prompt: "never runs", Status: apitypes.TurnQueued, CreatedAt: now},
		}
		// 一个停在 starting 的会话，它的轮次在等审批（模拟上次退出时的中间状态）。
		if err := tx.InsertSession(ctx, store.Session{ID: starting, AgentID: "mock", Workspace: h.srv.Workspace,
			Mode: "read-only", Status: apitypes.SessionStarting, CreatedAt: now, UpdatedAt: now}); err != nil {
			return err
		}
		if err := tx.InsertSession(ctx, store.Session{ID: waiting, AgentID: "mock", Workspace: h.srv.Workspace,
			Mode: "ask", Status: apitypes.SessionReady, ACPSessionID: "gone", CreatedAt: now, UpdatedAt: now}); err != nil {
			return err
		}
		turns = append(turns, store.Turn{ID: awaiting, SessionID: waiting, Prompt: "edit", Status: apitypes.TurnAwaitingApproval, CreatedAt: now, StartedAt: now})
		for _, turn := range turns {
			if _, err := tx.InsertTurn(ctx, turn); err != nil {
				return err
			}
		}
		if err := tx.InsertPermission(ctx, store.Permission{ID: perm, SessionID: waiting, TurnID: awaiting,
			ToolCallJSON: json.RawMessage(`{"toolCallId":"t1","kind":"edit"}`),
			OptionsJSON:  json.RawMessage(`[{"optionId":"allow-once","name":"Allow","kind":"allow_once"}]`),
			Status:       apitypes.PermissionPending, CreatedAt: now, ExpiresAt: now.Add(time.Hour)}); err != nil {
			return err
		}
		// 进程已经不在了：只删记录，不发信号。
		return tx.UpsertProcess(ctx, store.Process{SessionID: sid, PID: 1 << 22, PGID: 1 << 22, StartedAt: now, Command: "node gone.js"})
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := db.Close(); err != nil {
		t.Fatal(err)
	}

	h2 := newHarness(t, harnessOptions{Restart: h.srv})
	if turn := h2.turn(sid, running); turn.Status != apitypes.TurnInterrupted || turn.FinishedAt == nil {
		t.Errorf("running 的轮次 = %+v", turn)
	}
	if turn := h2.turn(waiting, awaiting); turn.Status != apitypes.TurnInterrupted {
		t.Errorf("awaiting_approval 的轮次 = %+v", turn)
	}
	if s := h2.detail(starting).Session; s.Status != apitypes.SessionDetached {
		t.Errorf("starting 的会话 = %+v", s)
	}
	w := h2.detail(waiting)
	if w.Session.Status != apitypes.SessionDetached || len(w.PendingPermissions) != 0 || w.Session.PendingPermissions != 0 {
		t.Errorf("等审批的会话 = %+v", w)
	}
	if turn := h2.turn(closed.Session.ID, orphan); turn.Status != apitypes.TurnCanceled {
		t.Errorf("已关闭会话里排队的轮次 = %+v", turn)
	}
	// 排队的两个轮次按顺序用 resume 续接执行。
	t1 := h2.waitFinished(sid, queued1)
	t2 := h2.waitFinished(sid, queued2)
	if t1.Status != apitypes.TurnSucceeded || t2.Status != apitypes.TurnSucceeded ||
		deref(t1.ResultText) != "queued one" || deref(t2.ResultText) != "queued two" || *t2.StartedAt < *t1.FinishedAt {
		t.Errorf("排队的轮次 = %+v / %+v", t1, t2)
	}
	resumes := callsFor(h2.mockCalls("session/resume"), acpID)
	if len(resumes) != 1 {
		t.Errorf("应 resume 一次：%+v", resumes)
	}
	s := h2.waitSessionStatus(sid, apitypes.SessionReady)
	if deref(s.ACPSessionID) != acpID {
		t.Errorf("续接后的会话 = %+v", s)
	}

	h2.flushEvents()
	var p apitypes.Permission
	resolved := eventsOf(h2.events(waiting), events.PermissionResolved, awaiting)
	if len(resolved) != 1 {
		t.Fatalf("permission.resolved = %+v", resolved)
	}
	json.Unmarshal(resolved[0].Data, &p)
	if p.Status != apitypes.PermissionExpired || deref(p.DecidedBy) != apitypes.DecidedByShutdown {
		t.Errorf("审批 = %+v", p)
	}
	var turn apitypes.Turn
	finished := eventsOf(h2.events(sid), events.TurnFinished, running)
	if len(finished) != 1 {
		t.Fatalf("turn.finished = %+v", finished)
	}
	json.Unmarshal(finished[0].Data, &turn)
	if turn.Status != apitypes.TurnInterrupted {
		t.Errorf("turn.finished = %+v", turn)
	}
	var detached bool
	for _, ev := range eventsOf(h2.events(starting), events.SessionStatus, "*") {
		var v apitypes.Session
		json.Unmarshal(ev.Data, &v)
		detached = detached || v.Status == apitypes.SessionDetached
	}
	if !detached {
		t.Error("starting 的会话没有 session.status detached 事件")
	}
	procs, err := h2.srv.App.Store.ListProcesses(ctx)
	if err != nil {
		t.Fatal(err)
	}
	for _, p := range procs {
		if p.PID == 1<<22 {
			t.Errorf("残留的进程记录没有清理：%+v", p)
		}
	}
}

// 优雅退出（§10）：运行中的轮次走取消流程但记为 interrupted；pending 的审批 expired（shutdown）；
// 执行器进程全部关闭；排队的轮次保留，重启后执行。
func TestSessionGracefulShutdown(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	slow := h.createAsync(h.sessionBody("mock", "", "scenario:slow"))
	h.waitTurnStatus(slow.Session.ID, slow.Turn.ID, apitypes.TurnRunning)
	queued := h.turnAsync(slow.Session.ID, "after restart")
	ask := h.createWait(h.sessionBody("mock", "ask", "scenario:edit-in"))
	if len(ask.PendingPermissions) != 1 {
		t.Fatalf("应有一个待审批：%+v", ask)
	}
	slowACP := deref(h.detail(slow.Session.ID).Session.ACPSessionID)
	pids := []int{h.mockPID(slowACP), h.mockPID(deref(ask.Session.ACPSessionID))}
	h.srv.Stop(t)

	for _, pid := range pids {
		if alive(pid) {
			t.Errorf("退出后执行器进程 %d 还在", pid)
		}
	}
	if n := len(callsFor(h.mockCalls("session/cancel"), slowACP)); n != 1 {
		t.Errorf("运行中的轮次应收到 session/cancel，次数 = %d", n)
	}
	ctx := context.Background()
	db, err := store.OpenReadOnly(ctx, h.srv.Paths().DB)
	if err != nil {
		t.Fatal(err)
	}
	check := func(id, want string) {
		t.Helper()
		turn, err := db.GetTurn(ctx, id)
		if err != nil || turn.Status != want {
			t.Errorf("轮次 %s = %+v, %v，期望 %s", id, turn, err, want)
		}
	}
	check(slow.Turn.ID, apitypes.TurnInterrupted)
	check(ask.Turn.ID, apitypes.TurnInterrupted)
	check(queued.Turn.ID, apitypes.TurnQueued)
	perm, err := db.GetPermission(ctx, ask.PendingPermissions[0].ID)
	if err != nil || perm.Status != apitypes.PermissionExpired || perm.DecidedBy != apitypes.DecidedByShutdown {
		t.Errorf("审批 = %+v, %v", perm, err)
	}
	for _, id := range []string{slow.Session.ID, ask.Session.ID} {
		if s, err := db.GetSession(ctx, id); err != nil || s.Status != apitypes.SessionDetached {
			t.Errorf("会话 %s = %+v, %v", id, s, err)
		}
	}
	if procs, err := db.ListProcesses(ctx); err != nil || len(procs) != 0 {
		t.Errorf("processes 表 = %+v, %v", procs, err)
	}
	db.Close()

	h2 := newHarness(t, harnessOptions{Restart: h.srv})
	if turn := h2.waitFinished(slow.Session.ID, queued.Turn.ID); turn.Status != apitypes.TurnSucceeded {
		t.Errorf("重启后排队的轮次 = %+v", turn)
	}
}
