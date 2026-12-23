//go:build unix

package app_test

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/app"
	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/store"
	"sn-workbench/apps/internal/supervisor"
	"sn-workbench/apps/internal/testutil"
)

func perm(t *testing.T, path string) os.FileMode {
	t.Helper()
	fi, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	return fi.Mode().Perm()
}

func TestServerLifecycle(t *testing.T) {
	var hookCalled atomic.Bool
	s := testutil.StartServer(t, testutil.ServerOptions{TCP: true, Setup: func(a *app.App) error {
		a.OnShutdown(func(context.Context) { hookCalled.Store(true) })
		return nil
	}})
	paths := s.Paths()

	// 权限：数据目录 0700，socket、token、endpoint.json、数据库 0600。
	if p := perm(t, s.DataDir); p != 0o700 {
		t.Errorf("数据目录权限 = %#o", p)
	}
	for _, f := range []string{s.Socket, paths.Token, paths.Endpoint, paths.DB} {
		if p := perm(t, f); p != 0o600 {
			t.Errorf("%s 权限 = %#o", filepath.Base(f), p)
		}
	}
	ep, err := config.ReadEndpoint(paths.Endpoint)
	if err != nil {
		t.Fatal(err)
	}
	if ep.PID != os.Getpid() || ep.Unix != s.Socket || "http://"+ep.TCP != s.TCPURL || ep.Version != "test" || ep.StartedAt == "" {
		t.Errorf("endpoint.json = %+v", ep)
	}
	if strings.HasSuffix(ep.TCP, ":0") || strings.HasSuffix(ep.TCP, ":8790") {
		t.Errorf("测试应使用随机端口：%s", ep.TCP)
	}

	// Unix socket 免认证；TCP 需要 token。
	resp, err := s.Unix.Get("http://local/api/health")
	if err != nil {
		t.Fatal(err)
	}
	var h apitypes.Health
	json.NewDecoder(resp.Body).Decode(&h)
	resp.Body.Close()
	if !h.OK || h.Version != "test" {
		t.Errorf("health = %+v", h)
	}
	resp, err = http.Get(s.TCPURL + "/api/config")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != 401 {
		t.Errorf("TCP 未认证访问 /api/config = %d", resp.StatusCode)
	}
	req, _ := http.NewRequest(http.MethodGet, s.TCPURL+"/api/config", nil)
	req.Header.Set("Authorization", "Bearer "+s.Token)
	resp, err = http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	var cfg apitypes.Config
	json.NewDecoder(resp.Body).Decode(&cfg)
	resp.Body.Close()
	if cfg.DataDir != s.DataDir || cfg.Listen.TCP != ep.TCP || cfg.Listen.Unix != s.Socket || cfg.WorkspaceRoots[0] != s.Workspace {
		t.Errorf("config = %+v", cfg)
	}

	// 同一个数据目录不能再启动第二个服务。
	_, err = app.New(context.Background(), app.Options{DataDir: s.DataDir, Getenv: func(string) string { return "" }, HomeDir: s.Home,
		Logger: slog.New(slog.DiscardHandler)})
	if !errors.Is(err, app.ErrAlreadyRunning) {
		t.Errorf("第二个服务应报 ErrAlreadyRunning，得到 %v", err)
	}

	// server.pid 是别的进程号时不删除；是本进程时删除。
	config.WritePID(paths.PID, os.Getpid())
	s.Stop(t)
	if !hookCalled.Load() {
		t.Error("退出时应调用 OnShutdown 回调")
	}
	for _, f := range []string{s.Socket, paths.Endpoint, paths.PID} {
		if _, err := os.Lstat(f); !errors.Is(err, os.ErrNotExist) {
			t.Errorf("退出后 %s 应被删除：%v", filepath.Base(f), err)
		}
	}
	if _, err := os.Stat(paths.DB); err != nil {
		t.Error("数据库文件应保留")
	}
	// 退出后锁已释放，可以重新启动。
	a, err := app.New(context.Background(), app.Options{DataDir: s.DataDir, Getenv: func(string) string { return "" }, HomeDir: s.Home,
		Logger: slog.New(slog.DiscardHandler)})
	if err != nil {
		t.Fatalf("退出后重新启动失败：%v", err)
	}
	a.Shutdown(context.Background())
}

func TestStaleSocketIsRemoved(t *testing.T) {
	base := testutil.ShortTempDir(t)
	dataDir := filepath.Join(base, "data")
	testutil.WriteConfig(t, dataDir, testutil.BaseConfig(t, false, base))
	sock := filepath.Join(dataDir, "workbench.sock")
	// 残留的 socket：监听后关闭，但不删除文件。
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	ln.(*net.UnixListener).SetUnlinkOnClose(false)
	ln.Close()
	opts := app.Options{DataDir: dataDir, Getenv: func(string) string { return "" }, HomeDir: base, Logger: slog.New(slog.DiscardHandler)}
	a, err := app.New(context.Background(), opts)
	if err != nil {
		t.Fatalf("残留 socket 应被删除：%v", err)
	}
	if err := a.Listen(true); err != nil {
		t.Fatal(err)
	}
	if a.TCPAddr() != "" {
		t.Error("Listen(true) 不应开 TCP")
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- a.Serve(ctx) }()
	client := testutil.UnixClient(sock)
	resp, err := client.Get("http://local/api/health")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	cancel()
	if err := <-done; err != nil {
		t.Fatal(err)
	}

	// socket 路径上是普通文件时报错，不删除它。
	os.WriteFile(sock, []byte("x"), 0o600)
	if _, err := app.New(context.Background(), opts); err == nil || !strings.Contains(err.Error(), "不是 socket") {
		t.Errorf("socket 路径是普通文件时应报错：%v", err)
	}
	if _, err := os.Stat(sock); err != nil {
		t.Error("不应删除不是 socket 的文件")
	}
}

func TestLiveSocketMeansAlreadyRunning(t *testing.T) {
	base := testutil.ShortTempDir(t)
	dataDir := filepath.Join(base, "data")
	shared := filepath.Join(base, "shared.sock")
	cfg := testutil.BaseConfig(t, false, base)
	cfg["listen"] = map[string]any{"tcp": "", "unix": shared}
	testutil.WriteConfig(t, dataDir, cfg)
	ln, err := net.Listen("unix", shared) // 另一个服务（不同数据目录）占用了同一个 socket
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	_, err = app.New(context.Background(), app.Options{DataDir: dataDir, Getenv: func(string) string { return "" }, HomeDir: base, Logger: slog.New(slog.DiscardHandler)})
	if !errors.Is(err, app.ErrAlreadyRunning) {
		t.Errorf("socket 可以连接时应报 ErrAlreadyRunning：%v", err)
	}
}

// TestResidualProcessCleanup：processes 表里记录的进程（会话的执行器和能力探测的进程）在启动时被清理；
// 进程号被复用（记录不符）的不动。
func TestResidualProcessCleanup(t *testing.T) {
	ctx := context.Background()
	base := testutil.ShortTempDir(t)
	dataDir := filepath.Join(base, "data")
	testutil.WriteConfig(t, dataDir, testutil.BaseConfig(t, false, base))
	if _, err := config.EnsureDataDir(dataDir); err != nil {
		t.Fatal(err)
	}
	start := func() *supervisor.Process {
		p, err := supervisor.Start(supervisor.Spec{Path: "/bin/sh", Args: []string{"-c", "sleep 300 & wait"}, Dir: base, Env: []string{"PATH=/usr/bin:/bin"}})
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() {
			p.Signal(syscall.SIGKILL)
			<-p.Exited()
		})
		return p
	}
	residual, probe, unrelated := start(), start(), start()
	db, err := store.Open(ctx, filepath.Join(dataDir, "workbench.db"))
	if err != nil {
		t.Fatal(err)
	}
	now := store.Now()
	err = db.Write(ctx, func(tx *store.Tx) error {
		for _, id := range []string{"ses_r", "ses_u"} {
			if err := tx.InsertSession(ctx, store.Session{ID: id, AgentID: "mock", Workspace: base, Mode: "read-only", Status: "busy", CreatedAt: now, UpdatedAt: now}); err != nil {
				return err
			}
		}
		r := residual.Record()
		if err := tx.UpsertProcess(ctx, store.Process{SessionID: "ses_r", PID: r.PID, PGID: r.PGID, StartedAt: r.StartedAt, Command: r.Command}); err != nil {
			return err
		}
		p := probe.Record()
		if _, err := tx.InsertProbeProcess(ctx, store.Process{ProbeAgent: "mock", PID: p.PID, PGID: p.PGID, StartedAt: p.StartedAt, Command: p.Command}); err != nil {
			return err
		}
		u := unrelated.Record()
		// 记录的启动时间是一小时前：同一个进程号现在属于别的程序。
		return tx.UpsertProcess(ctx, store.Process{SessionID: "ses_u", PID: u.PID, PGID: u.PGID, StartedAt: u.StartedAt.Add(-time.Hour), Command: u.Command})
	})
	db.Close()
	if err != nil {
		t.Fatal(err)
	}

	a, err := app.New(ctx, app.Options{DataDir: dataDir, Getenv: func(string) string { return "" }, HomeDir: base, Logger: slog.New(slog.DiscardHandler)})
	if err != nil {
		t.Fatal(err)
	}
	defer a.Shutdown(ctx)
	for _, p := range []*supervisor.Process{residual, probe} {
		select {
		case <-p.Exited():
		case <-time.After(10 * time.Second):
			t.Fatal("残留进程没有被清理")
		}
	}
	time.Sleep(50 * time.Millisecond)
	if unrelated.ExitState() != nil || !supervisor.GroupAlive(unrelated.PGID()) {
		t.Fatal("记录不符的进程不应被结束")
	}
	if procs, _ := a.Store.ListProcesses(ctx); len(procs) != 0 {
		t.Errorf("清理后 processes 表应为空：%+v", procs)
	}
}

func TestRunStopsOnContextCancel(t *testing.T) {
	base := testutil.ShortTempDir(t)
	dataDir := filepath.Join(base, "data")
	testutil.WriteConfig(t, dataDir, testutil.BaseConfig(t, true, base))
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() {
		done <- app.Run(ctx, app.Options{DataDir: dataDir, Getenv: func(string) string { return "" }, HomeDir: base, NoTCP: true,
			Version: "test", Logger: slog.New(slog.NewTextHandler(io.Discard, nil))})
	}()
	sock := filepath.Join(dataDir, "workbench.sock")
	deadline := time.Now().Add(10 * time.Second)
	for {
		if resp, err := testutil.UnixClient(sock).Get("http://local/api/health"); err == nil {
			resp.Body.Close()
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("服务没有启动")
		}
		time.Sleep(20 * time.Millisecond)
	}
	ep, _ := config.ReadEndpoint(filepath.Join(dataDir, "endpoint.json"))
	if ep == nil || ep.TCP != "" {
		t.Errorf("--no-tcp 时 endpoint.json 的 tcp 应为空：%+v", ep)
	}
	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(app.ShutdownTimeout):
		t.Fatal("Run 没有退出")
	}
	if _, err := os.Lstat(sock); !errors.Is(err, os.ErrNotExist) {
		t.Error("退出后 socket 应被删除")
	}
}

// 退出时不等还没发来请求的连接（浏览器的预连接等）：http.Server.Shutdown 对这种连接要等 5 秒才当作空闲。
func TestShutdownClosesUnusedConnections(t *testing.T) {
	s := testutil.StartServer(t, testutil.ServerOptions{TCP: true})
	unix, err := net.Dial("unix", s.Socket)
	if err != nil {
		t.Fatal(err)
	}
	defer unix.Close()
	tcp, err := net.Dial("tcp", strings.TrimPrefix(s.TCPURL, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	defer tcp.Close()
	time.Sleep(200 * time.Millisecond) // 等服务接受连接
	start := time.Now()
	s.Stop(t)
	if d := time.Since(start); d > 3*time.Second {
		t.Errorf("退出用了 %v：没有关闭还没发来请求的连接", d)
	}
	for _, c := range []net.Conn{unix, tcp} {
		c.SetReadDeadline(time.Now().Add(time.Second))
		if _, err := c.Read(make([]byte, 1)); err == nil {
			t.Errorf("%s 连接应已被服务关闭", c.LocalAddr().Network())
		}
	}
}
