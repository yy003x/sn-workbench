//go:build unix

package app_test

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/app"
	"sn-workbench/apps/internal/store"
	"sn-workbench/apps/internal/supervisor"
	"sn-workbench/apps/internal/testutil"
)

func TestMain(m *testing.M) { os.Exit(testutil.RunMain(m)) }

// writeRegistry 把执行器条目写成注册表文件（JSON 也是合法的 YAML），返回路径。
func writeRegistry(t *testing.T, dir string, agents ...map[string]any) string {
	t.Helper()
	data, err := json.Marshal(map[string]any{"agents": agents})
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "agents.yaml")
	if err := os.WriteFile(path, data, 0o644); err != nil {
		t.Fatal(err)
	}
	return path
}

// waitProbeRow 等 processes 表里出现执行器 agent 的探测进程记录。
func waitProbeRow(t *testing.T, list func() ([]store.Process, error), agent string) store.Process {
	t.Helper()
	deadline := time.Now().Add(15 * time.Second)
	for time.Now().Before(deadline) {
		procs, _ := list() // 数据库还没建好或还没迁移时报错，继续等
		for _, p := range procs {
			if p.ProbeAgent == agent {
				return p
			}
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("processes 表里没有出现 %s 的探测进程", agent)
	return store.Process{}
}

// 能力探测启动的执行器进程在探测期间记在 processes 表里（session_id 为空），探测正常结束后记录被删除。
func TestProbeProcessIsRecordedWhileProbing(t *testing.T) {
	testutil.RequireAgents(t)
	base := testutil.ShortTempDir(t)
	// 先等 1 秒再换成 mock：留出时间观察探测中的记录。
	registry := writeRegistry(t, base, map[string]any{
		"id": "slowmock", "name": "Slow mock", "command": "/bin/sh",
		"args":  []string{"-c", "sleep 1; exec node " + testutil.MockAgentScript(t)},
		"env":   map[string]any{"set": map[string]string{"SNW_MOCK_STATE_DIR": filepath.Join(base, "mock-state")}},
		"modes": map[string]any{"read-only": map[string]any{"acp_mode": "plan"}}, "isolation": "partial", "install_hint": "-",
	})
	s := testutil.StartServer(t, testutil.ServerOptions{Config: map[string]any{"agents_file": registry}})
	ctx := context.Background()

	row := waitProbeRow(t, func() ([]store.Process, error) { return s.App.Store.ListProcesses(ctx) }, "slowmock")
	if row.SessionID != "" || row.PID <= 0 || row.PGID != row.PID || !strings.HasPrefix(row.Command, "/bin/sh -c sleep 1; exec node ") {
		t.Errorf("探测进程的记录 = %+v", row)
	}

	deadline := time.Now().Add(30 * time.Second)
	for {
		resp, err := s.Unix.Get("http://local/api/agents")
		if err != nil {
			t.Fatal(err)
		}
		var list apitypes.AgentList
		json.NewDecoder(resp.Body).Decode(&list)
		resp.Body.Close()
		if len(list.Agents) == 1 && (list.Agents[0].Capabilities != nil || list.Agents[0].ProbeError != nil) {
			if list.Agents[0].ProbeError != nil {
				t.Fatalf("探测失败：%s", *list.Agents[0].ProbeError)
			}
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("探测没有结束")
		}
		time.Sleep(50 * time.Millisecond)
	}
	if procs, err := s.App.Store.ListProcesses(ctx); err != nil || len(procs) != 0 {
		t.Errorf("探测结束后 processes 表应为空：%+v %v", procs, err)
	}
	if supervisor.GroupAlive(row.PGID) {
		t.Errorf("探测进程组 %d 还在", row.PGID)
	}
}

// 服务在能力探测中途被 SIGKILL：执行器既不回答、也不理会 stdin 关闭，进程组留了下来。
// 重启时按 processes 表的记录（进程组存活，启动时间和命令一致）结束它；另起的无关进程不受影响。
func TestRestartCleansProbeKilledMidway(t *testing.T) {
	bin := testutil.Binary(t)
	ctx := context.Background()
	base := testutil.ShortTempDir(t)
	dataDir, home, ws := filepath.Join(base, "data"), filepath.Join(base, "home"), filepath.Join(base, "ws")
	for _, d := range []string{home, ws} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	// sleep 后面再跟一条命令，避免 sh 用 exec 执行最后一条命令、改掉组长的命令行。
	registry := writeRegistry(t, base, map[string]any{
		"id": "linger", "name": "Linger", "command": "/bin/sh", "args": []string{"-c", "sleep 300; exit 0"},
		"modes": map[string]any{"read-only": map[string]any{}}, "isolation": "partial", "install_hint": "-",
	})
	testutil.WriteConfig(t, dataDir, map[string]any{
		"listen":          map[string]any{"tcp": ""},
		"workspace_roots": []string{ws},
		"root_dir":        testutil.RepoRoot(t),
		"agents_file":     registry,
	})

	// 第一次运行：前台的 serve，探测会一直等 initialize 的回复（ProbeTimeout 是 60 秒）。
	serve := exec.Command(bin, "--data-dir", dataDir, "serve")
	serve.Env = testutil.Env(home)
	var output lockedBuffer
	serve.Stdout, serve.Stderr = &output, &output
	if err := serve.Start(); err != nil {
		t.Fatal(err)
	}
	exited := make(chan struct{})
	go func() {
		serve.Wait()
		close(exited)
	}()
	t.Cleanup(func() {
		serve.Process.Kill()
		<-exited
		if t.Failed() {
			log, _ := os.ReadFile(filepath.Join(dataDir, "logs", "server.log"))
			t.Logf("serve 的输出：\n%s\nserver.log：\n%s", output.String(), log)
		}
	})
	var ro *store.DB
	row := waitProbeRow(t, func() ([]store.Process, error) {
		if ro == nil {
			db, err := store.OpenReadOnly(ctx, filepath.Join(dataDir, "workbench.db"))
			if err != nil {
				return nil, err
			}
			ro = db
		}
		return ro.ListProcesses(ctx)
	}, "linger")
	ro.Close()
	t.Cleanup(func() { syscall.Kill(-row.PGID, syscall.SIGKILL) }) // 清理失败时也不留下进程

	if err := serve.Process.Signal(syscall.SIGKILL); err != nil {
		t.Fatal(err)
	}
	<-exited
	time.Sleep(200 * time.Millisecond)
	if !supervisor.GroupAlive(row.PGID) {
		t.Fatalf("探测进程组 %d 在服务被杀后就没了，测不到重启时的清理", row.PGID)
	}

	// 无关的进程，单独一个进程组。
	unrelated := exec.Command("sleep", "300")
	unrelated.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := unrelated.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		unrelated.Process.Kill()
		unrelated.Wait()
	})

	// 重启：app.New 先清理残留进程。
	var logs lockedBuffer
	a, err := app.New(ctx, app.Options{DataDir: dataDir, Getenv: func(string) string { return "" }, HomeDir: home,
		Logger: slog.New(slog.NewTextHandler(&logs, nil))})
	if err != nil {
		t.Fatal(err)
	}
	defer a.Shutdown(ctx)
	if supervisor.GroupAlive(row.PGID) {
		t.Errorf("残留的探测进程组 %d 没有被清理", row.PGID)
	}
	if err := unrelated.Process.Signal(syscall.Signal(0)); err != nil || !supervisor.GroupAlive(unrelated.Process.Pid) {
		t.Error("无关的进程被误杀了")
	}
	if !strings.Contains(logs.String(), "已结束残留的执行器进程 probe_agent=linger") {
		t.Errorf("日志里没有结束探测进程的记录：\n%s", logs.String())
	}
	if procs, err := a.Store.ListProcesses(ctx); err != nil || len(procs) != 0 {
		t.Errorf("清理后 processes 表应为空：%+v %v", procs, err)
	}
}

// lockedBuffer 是可以在多个 goroutine 里写的缓冲区。
type lockedBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (l *lockedBuffer) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.Write(p)
}

func (l *lockedBuffer) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.String()
}
