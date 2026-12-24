//go:build unix

package session_test

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
	"sn-workbench/apps/internal/store"
	"sn-workbench/apps/internal/testutil"
)

func TestRecheckLaunchAfterRestart(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: map[string]any{"policy": map[string]any{"allow_full_access": true}}})
	allowed := h.subdir("allowed")
	replaced := h.subdir("allowed/replaced")
	full := h.createWait(h.sessionBody("mock", "full-access", "first", "workspace", allowed))
	outside := h.createWait(h.sessionBody("mock", "", "second"))
	link := h.createWait(h.sessionBody("mock", "", "third", "workspace", replaced))
	h.srv.Stop(t)

	if err := os.Remove(replaced); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(h.srv.Workspace, replaced); err != nil {
		t.Fatal(err)
	}
	testutil.WriteConfig(t, h.srv.DataDir, map[string]any{
		"workspace_roots": []string{allowed}, "agents_file": h.srv.Registry, "root_dir": testutil.RepoRoot(t),
		"listen": map[string]any{"tcp": ""},
	})
	ctx := t.Context()
	db, err := store.Open(ctx, h.srv.Paths().DB)
	if err != nil {
		t.Fatal(err)
	}
	cases := []struct{ session, turn, code string }{
		{full.Session.ID, "trn_FULL", apitypes.CodeModeNotSupported},
		{outside.Session.ID, "trn_OUTSIDE", apitypes.CodeWorkspaceNotAllowed},
		{link.Session.ID, "trn_LINK", apitypes.CodeWorkspaceNotAllowed},
	}
	err = db.Write(ctx, func(tx *store.Tx) error {
		for _, tc := range cases {
			if _, err := tx.InsertTurn(ctx, store.Turn{ID: tc.turn, SessionID: tc.session, Status: apitypes.TurnQueued,
				Prompt: "scenario:exec", CreatedAt: store.Now()}); err != nil {
				return err
			}
		}
		return nil
	})
	if err := errors.Join(err, db.Close()); err != nil {
		t.Fatal(err)
	}
	h = newHarness(t, harnessOptions{Restart: h.srv})
	for _, tc := range cases {
		turn := h.waitFinished(tc.session, tc.turn)
		if turn.Status != apitypes.TurnFailed || turn.Error == nil || turn.Error.Code != tc.code {
			t.Fatalf("恢复轮次 = %+v", turn)
		}
		h.problem("POST", "/api/sessions/"+tc.session+"/turns", map[string]any{"prompt": "again"}, 400, tc.code)
	}
	if calls := h.mockCalls("session/resume", "session/load"); len(calls) != 0 {
		t.Fatalf("不应续接：%v", calls)
	}

	// 启动失败时 error 在 turn.finished 后面，从后者续传仍然要补完并结束。
	h.flushEvents()
	tc := cases[0]
	finished := eventsOf(h.events(tc.session), events.TurnFinished, tc.turn)
	if len(finished) != 1 {
		t.Fatalf("turn.finished = %v", finished)
	}
	resp := h.openSSE("GET", "/api/sessions/"+tc.session+"/events?turn="+tc.turn, nil,
		"Last-Event-ID", strconv.FormatInt(finished[0].Seq, 10))
	defer resp.Body.Close()
	var got []string
	err = readSSE(resp.Body, func(ev sseEvent) bool {
		got = append(got, ev.Event)
		return true
	})
	if err != nil || !slices.Equal(got, []string{events.Error, events.StreamEnd}) {
		t.Fatalf("启动失败后的续传 = %v, %v", got, err)
	}
}

func TestLiveLimitWhileAwaitingApproval(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: limits("max_live_sessions", 1, "max_running_turns", 1)})
	first := h.createWait(h.sessionBody("mock", "ask", "scenario:exec"))
	if first.Turn.Status != apitypes.TurnAwaitingApproval {
		t.Fatalf("首轮 = %+v", first.Turn)
	}
	var waiting []apitypes.TurnResult
	for range 3 {
		waiting = append(waiting, h.createAsync(h.sessionBody("mock", "", "queued")))
	}
	// 等待在线名额期间关闭、删除都不依赖其他会话释放名额。
	h.purge(waiting[0].Session.ID)
	h.call("DELETE", "/api/sessions/"+waiting[1].Session.ID, nil, http.StatusOK, nil)
	last := waiting[2]
	if s := h.detail(last.Session.ID).Session; s.Status != apitypes.SessionStarting || s.ACPSessionID != nil {
		t.Fatalf("不应提前启动：%+v", s)
	}
	procs, err := h.srv.App.Store.ListProcesses(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	for _, p := range procs {
		if p.SessionID != "" && p.SessionID != first.Session.ID {
			t.Fatalf("等待审批期间额外启动进程：%+v", p)
		}
	}
	h.cancel(first.Session.ID, "")
	if turn := h.waitFinished(last.Session.ID, last.Turn.ID); turn.Status != apitypes.TurnSucceeded {
		t.Fatalf("名额释放后 = %+v", turn)
	}
	for _, res := range waiting[:2] {
		if _, err := os.Stat(filepath.Join(h.srv.Paths().SessionLogsDir, res.Session.ID+".stderr.log")); !os.IsNotExist(err) {
			t.Errorf("关闭后不应启动进程：%s，%v", res.Session.ID, err)
		}
	}
}

func TestIdleExitKillsRemainingGroup(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "", "ready"))
	pid := h.mockPID(deref(res.Session.ACPSessionID))
	child := exec.Command("sleep", "60")
	child.SysProcAttr = &syscall.SysProcAttr{Setpgid: true, Pgid: pid}
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	defer child.Process.Kill()
	exited := make(chan error, 1)
	go func() { exited <- child.Wait() }()
	if err := syscall.Kill(pid, syscall.SIGKILL); err != nil {
		t.Fatal(err)
	}
	h.waitSessionStatus(res.Session.ID, apitypes.SessionDetached)
	select {
	case err := <-exited:
		if err == nil {
			t.Fatal("进程组内的子进程没有收到信号")
		}
	case <-time.After(3 * time.Second):
		t.Fatal("进程组内的子进程未退出")
	}
}

func TestBlockedPromptDoesNotBlockCancellation(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "", "ready"))
	pid := h.mockPID(deref(res.Session.ACPSessionID))
	if err := syscall.Kill(pid, syscall.SIGSTOP); err != nil {
		t.Fatal(err)
	}
	defer func() {
		if alive(pid) {
			syscall.Kill(pid, syscall.SIGCONT)
		}
	}()
	sid := res.Session.ID
	next := h.turnAsync(sid, strings.Repeat("x", 190<<10))
	h.waitTurnStatus(sid, next.Turn.ID, apitypes.TurnRunning)
	ctx, cancel := context.WithTimeout(t.Context(), 14*time.Second)
	defer cancel()
	got, err := h.srv.App.Sessions.Cancel(ctx, sid, next.Turn.ID)
	if err != nil || !slices.Equal(got, []string{next.Turn.ID}) || alive(pid) {
		t.Fatalf("阻塞写入时取消失败：%v，%v", got, err)
	}
}

func TestCloseContinuesAfterDisconnect(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createAsync(h.sessionBody("mock", "", "scenario:slow"))
	sid := res.Session.ID
	h.waitTurnStatus(sid, res.Turn.ID, apitypes.TurnRunning)
	pid := h.mockPID(deref(h.detail(sid).Session.ACPSessionID))
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	_, err := h.srv.App.Sessions.Close(ctx, sid)
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("首次关闭 = %v", err)
	}
	h.waitSessionStatus(sid, apitypes.SessionClosed)
	if alive(pid) {
		t.Fatal("关闭完成后进程仍然存在")
	}
	h.purge(sid)
}

// 只让指定的写操作在测试数据库里失败，其他事务、执行器和事件流照常运行。
func failUpdate(t *testing.T, h *harness, clause string) func() {
	t.Helper()
	db, err := sql.Open("sqlite", h.srv.Paths().DB+"?_pragma=busy_timeout(5000)")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { db.Close() })
	if _, err := db.Exec("CREATE TRIGGER deny_update BEFORE UPDATE ON " + clause + " BEGIN SELECT RAISE(ABORT, 'write denied'); END"); err != nil {
		t.Fatal(err)
	}
	return func() {
		t.Helper()
		if _, err := db.Exec("DROP TRIGGER deny_update"); err != nil {
			t.Fatal(err)
		}
	}
}

func TestNoPromptBeforeRunningCommit(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	allow := failUpdate(t, h, "turns WHEN NEW.status = 'running'")
	res := h.createWait(h.sessionBody("mock", "", "no prompt"))
	allow()
	h.flushEvents()
	if res.Turn.Status != apitypes.TurnFailed || res.Turn.StartedAt != nil || len(h.mockCalls("session/prompt")) != 0 ||
		len(eventsOf(h.events(res.Session.ID), events.TurnStarted, res.Turn.ID)) != 0 {
		t.Fatalf("写库失败时轮次不应开始：%+v", res.Turn)
	}
}

func TestApprovalCanRetryAfterCommitFailure(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "ask", "scenario:edit-in"))
	sid, p := res.Session.ID, res.PendingPermissions[0]
	// 审批已更新，但同一事务中轮次更新失败，必须整体回滚。
	allow := failUpdate(t, h, "turns WHEN OLD.status = 'awaiting_approval' AND NEW.status = 'running'")
	if _, err := h.srv.App.Sessions.Decide(t.Context(), sid, p.ID, optionOfKind(t, p, "allow_once")); err == nil {
		t.Fatal("审批写库失败应返回错误")
	}
	allow()
	h.decide(sid, p.ID, optionOfKind(t, p, "reject_once"))
	h.waitFinished(sid, res.Turn.ID)
	if _, err := os.Stat(filepath.Join(h.srv.Workspace, "mock.txt")); !os.IsNotExist(err) {
		t.Fatal("未提交的批准不应触发写文件")
	}
	h.flushEvents()
	if got := eventsOf(h.events(sid), events.PermissionResolved, res.Turn.ID); len(got) != 1 {
		t.Fatalf("审批结果事件 = %v", got)
	}
}

func TestPatchRollbackAndSnapshot(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{})
	res := h.createWait(h.sessionBody("mock", "", "before", "model", "mock-small"))
	sid, acpID := res.Session.ID, deref(res.Session.ACPSessionID)
	// 探测缓存里有执行器已不接受的模型，权限切换成功后第二步会失败。
	row := waitProbed(t, h, "mock")
	row.ConfigOptionsJSON = json.RawMessage(strings.ReplaceAll(string(row.ConfigOptionsJSON), "mock-large", "obsolete"))
	ctx := t.Context()
	if err := h.srv.App.Store.Write(ctx, func(tx *store.Tx) error { return tx.UpsertAgentProbe(ctx, row) }); err != nil {
		t.Fatal(err)
	}
	path := "/api/sessions/" + sid
	h.problem("PATCH", path, map[string]any{"mode": "workspace-write", "model": "obsolete"}, 400, apitypes.CodeInvalidOptionValue)
	allow := failUpdate(t, h, "sessions WHEN NEW.mode = 'workspace-write'")
	mode := "workspace-write"
	if _, err := h.srv.App.Sessions.Patch(ctx, sid, apitypes.PatchSessionRequest{Mode: &mode}); err == nil {
		t.Fatal("保存失败应返回错误")
	}
	allow()
	var modes []string
	for _, c := range callsFor(h.mockCalls("session/set_mode"), acpID) {
		var p struct{ ModeID string }
		if err := json.Unmarshal(c.Params, &p); err != nil {
			t.Fatal(err)
		}
		modes = append(modes, p.ModeID)
	}
	if !slices.Equal(modes, []string{"plan", "acceptEdits", "plan", "acceptEdits", "plan"}) || h.detail(sid).Session.Mode != "read-only" {
		t.Fatalf("权限回滚 = %v", modes)
	}
	h.call("PATCH", path, map[string]any{"mode": mode, "title": "after"}, 200, nil)
	h.flushEvents()
	evs := eventsOf(h.events(sid), events.SessionStatus, "*")
	var latest apitypes.Session
	if err := json.Unmarshal(evs[len(evs)-1].Data, &latest); err != nil || latest.Mode != mode || deref(latest.Title) != "after" {
		t.Fatalf("配置快照 = %+v，%v", latest, err)
	}
}
