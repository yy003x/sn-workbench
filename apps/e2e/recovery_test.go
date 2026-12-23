//go:build e2e

package e2e

import (
	"context"
	"encoding/json"
	"net/http"
	"os"
	"os/exec"
	"strings"
	"syscall"
	"testing"
	"time"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/store"
	"sn-workbench/apps/internal/testutil"
)

// 重启恢复：运行中用 SIGKILL 杀掉服务，再重新启动。检查：
//   - 运行中的轮次变为 interrupted，待审批项变为 expired（shutdown），会话变为 detached；
//   - 排队中的轮次继续执行（用 resume 续接）；
//   - 上次留下的执行器进程组被清理（会话的执行器，以及被杀时还在进行的能力探测）；另起的一个无关 sleep 进程仍然存活；
//   - 历史完整，可以查询。
//
// mock 在 stdin 关闭时会自己退出，服务被杀后它的进程组也就没了，测不到清理。所以这里用 mock-linger：
// 进程组的组长是一个 sh，mock 退出后它还在 sleep，组长的命令行和启动时间与 processes 表的记录一致，
// 只有重启时的清理才会结束它。
func TestRestartRecovery(t *testing.T) {
	t.Parallel()
	s := newServer(t, serverOptions{agents: func(s *server) []map[string]any {
		linger := s.mockAgent()
		linger["id"], linger["name"] = "mock-linger", "Mock（服务被杀后进程组仍在）"
		linger["command"] = "/bin/sh"
		// sleep 后面再跟一条命令，避免 sh 用 exec 执行最后一条命令、改掉组长的命令行。
		linger["args"] = []string{"-c", "node " + testutil.MockAgentScript(t) + "; sleep 300; exit 0"}
		return []map[string]any{linger}
	}})
	s.start()

	// A：slow 运行中，后面排着一轮；B：ask 下的 edit-in 在等审批。
	var a apitypes.TurnResult
	s.call(request{via: viaUnix, method: "POST", path: "/api/sessions", body: s.sessionBody("mock-linger", "", "scenario:slow")}, http.StatusAccepted, &a)
	s.waitStatus(viaUnix, a.Session.ID, a.Turn.ID, apitypes.TurnRunning)
	var queued apitypes.TurnResult
	s.call(request{via: viaUnix, method: "POST", path: "/api/sessions/" + a.Session.ID + "/turns", body: map[string]any{"prompt": "after restart"}}, http.StatusAccepted, &queued)
	var b apitypes.TurnResult
	s.call(request{via: viaUnix, method: "POST", path: "/api/sessions?wait=1", body: s.sessionBody("mock-linger", "ask", "scenario:edit-in")}, http.StatusOK, &b)
	if b.Turn.Status != apitypes.TurnAwaitingApproval || len(b.PendingPermissions) != 1 {
		t.Fatalf("B 应停在等待审批：%+v", b)
	}
	var groups []int
	acpIDs := map[string]string{}
	for _, sid := range []string{a.Session.ID, b.Session.ID} {
		acpID := deref(s.detail(viaUnix, sid).Session.ACPSessionID)
		acpIDs[sid] = acpID
		pgid, err := syscall.Getpgid(s.mockPID(acpID))
		if err != nil {
			t.Fatal(err)
		}
		groups = append(groups, pgid)
	}

	// 无关的 sleep 进程，单独一个进程组。
	sleep := exec.Command("sleep", "300")
	sleep.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := sleep.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		sleep.Process.Kill()
		sleep.Wait()
	})

	// 杀之前的进程记录：除了 A、B 的执行器，启动时的能力探测可能还在进行（mock-linger 的探测进程
	// 在 stdin 关闭后还会 sleep），它们也记在 processes 表里，重启时一并清理。
	recorded := s.processRows()

	// SIGKILL 服务。
	pid := s.ep.PID
	if err := syscall.Kill(pid, syscall.SIGKILL); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(10 * time.Second)
	for alive(pid) && time.Now().Before(deadline) {
		time.Sleep(50 * time.Millisecond)
	}
	if alive(pid) {
		t.Fatalf("服务进程 %d 没有退出", pid)
	}
	time.Sleep(500 * time.Millisecond) // 让 mock 读到 stdin 关闭后退出，只剩组长的 sh
	for _, g := range groups {
		if !groupAlive(g) {
			t.Fatalf("执行器进程组 %d 在服务被杀后就没了，测不到重启时的清理", g)
		}
	}
	var probeGroups []int
	for _, p := range recorded {
		if p.ProbeAgent != "" && groupAlive(p.PGID) {
			probeGroups = append(probeGroups, p.PGID)
			t.Cleanup(func() { syscall.Kill(-p.PGID, syscall.SIGKILL) }) // 清理失败时也不留下进程
		}
	}
	t.Logf("服务被杀时还在的探测进程组：%v", probeGroups)

	// 重新启动：清理残留的进程组，恢复状态。
	s.start()
	if s.ep.PID == pid {
		t.Fatal("应是新的服务进程")
	}
	for _, g := range groups {
		if groupAlive(g) {
			t.Errorf("残留的执行器进程组 %d 没有被清理", g)
		}
	}
	for _, g := range probeGroups {
		if groupAlive(g) {
			t.Errorf("残留的探测进程组 %d 没有被清理", g)
		}
	}
	if !alive(sleep.Process.Pid) {
		t.Error("无关的 sleep 进程被误杀了")
	}
	log, _ := os.ReadFile(s.paths().ServerLog)
	if n := strings.Count(string(log), "已结束残留的执行器进程 session="); n != len(groups) {
		t.Errorf("server.log 里结束会话执行器的记录有 %d 条，期望 %d", n, len(groups))
	}

	if turn := s.turn(viaUnix, a.Session.ID, a.Turn.ID); turn.Status != apitypes.TurnInterrupted || turn.FinishedAt == nil {
		t.Errorf("运行中的轮次 = %+v", turn)
	}
	if turn := s.turn(viaUnix, b.Session.ID, b.Turn.ID); turn.Status != apitypes.TurnInterrupted {
		t.Errorf("等待审批的轮次 = %+v", turn)
	}
	bd := s.detail(viaUnix, b.Session.ID)
	if bd.Session.Status != apitypes.SessionDetached || len(bd.PendingPermissions) != 0 {
		t.Errorf("B = %+v", bd)
	}
	var expired bool
	for _, ev := range s.events(viaUnix, b.Session.ID) {
		if ev.Type != "permission.resolved" {
			continue
		}
		var p apitypes.Permission
		json.Unmarshal(ev.Data, &p)
		expired = expired || (p.ID == b.PendingPermissions[0].ID && p.Status == apitypes.PermissionExpired && deref(p.DecidedBy) == apitypes.DecidedByShutdown)
	}
	if !expired {
		t.Error("待审批项应变为 expired（decided_by shutdown）")
	}
	// 排队的轮次用 resume 续接后执行。
	if turn := s.waitFinished(viaUnix, a.Session.ID, queued.Turn.ID); turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != "after restart" {
		t.Errorf("排队的轮次 = %+v", turn)
	}
	ad := s.detail(viaUnix, a.Session.ID)
	if len(ad.Turns) != 2 || deref(ad.Session.ACPSessionID) != acpIDs[a.Session.ID] {
		t.Errorf("A 的历史 = %+v", ad)
	}
	if len(s.mockCalls("session/resume")) == 0 {
		t.Error("排队的轮次应通过 session/resume 续接")
	}
	var list apitypes.SessionList
	s.call(request{via: viaUnix, method: "GET", path: "/api/sessions?agent=mock-linger"}, http.StatusOK, &list)
	if len(list.Sessions) != 2 {
		t.Errorf("历史里的会话 = %+v", list.Sessions)
	}
}

// processRows 用只读连接读出 processes 表（服务运行时也可以读）。
func (s *server) processRows() []store.Process {
	s.t.Helper()
	ctx := context.Background()
	db, err := store.OpenReadOnly(ctx, s.paths().DB)
	if err != nil {
		s.t.Fatal(err)
	}
	defer db.Close()
	procs, err := db.ListProcesses(ctx)
	if err != nil {
		s.t.Fatal(err)
	}
	return procs
}
