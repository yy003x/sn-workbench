//go:build unix

// Package testutil 是测试辅助：仓库根目录定位、短路径临时目录、隔离 HOME、构建可执行文件，以及进程内的服务。
//
// 测试一律使用临时目录和随机端口（或不开 TCP），不碰真实的数据目录，也不绑定 8790。
package testutil

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"go.yaml.in/yaml/v3"

	"sn-workbench/apps/internal/app"
	"sn-workbench/apps/internal/config"
)

// RepoRoot 返回仓库根目录：从当前目录向上找到含 apps/go.mod 的目录。
func RepoRoot(t testing.TB) string {
	t.Helper()
	dir, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	for {
		if _, err := os.Stat(filepath.Join(dir, "apps", "go.mod")); err == nil {
			real, err := filepath.EvalSymlinks(dir)
			if err != nil {
				t.Fatal(err)
			}
			return real
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			t.Fatal("找不到仓库根目录（含 apps/go.mod 的目录）")
		}
		dir = parent
	}
}

// ShortTempDir 在 /tmp 下创建短路径的临时目录（Unix socket 路径不能超过 100 字节），测试结束时删除。
// 返回的路径已解析符号链接。
func ShortTempDir(t testing.TB) string {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "snw-")
	if err != nil {
		t.Fatal(err)
	}
	real, err := filepath.EvalSymlinks(dir)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(real) })
	return real
}

// IsolateHome 把 HOME 指向新的临时目录，并清除 SN_WORKBENCH_* 环境变量，返回新的 HOME。
// 使用 t.Setenv，不能和 t.Parallel 一起用。
func IsolateHome(t *testing.T) string {
	t.Helper()
	home := ShortTempDir(t)
	t.Setenv("HOME", home)
	for _, kv := range os.Environ() {
		if name, _, _ := strings.Cut(kv, "="); strings.HasPrefix(name, "SN_WORKBENCH_") {
			t.Setenv(name, "")
			os.Unsetenv(name)
		}
	}
	return home
}

// Env 返回运行子进程用的环境变量：继承当前环境，去掉 SN_WORKBENCH_*，HOME 改为 home，再追加 extra。
func Env(home string, extra ...string) []string {
	var env []string
	for _, kv := range os.Environ() {
		name, _, _ := strings.Cut(kv, "=")
		if strings.HasPrefix(name, "SN_WORKBENCH_") || name == "HOME" {
			continue
		}
		env = append(env, kv)
	}
	return append(append(env, "HOME="+home), extra...)
}

var (
	binOnce sync.Once
	binPath string
	binDir  string
	binErr  error
)

// Binary 构建 sn-workbench 可执行文件并返回路径。每个测试进程只构建一次；
// 用了它的测试包要在 TestMain 里调用 RunMain，以便最后删除构建产物。
func Binary(t testing.TB) string {
	t.Helper()
	binOnce.Do(func() {
		root := RepoRoot(t)
		binDir, binErr = os.MkdirTemp("/tmp", "snw-bin-")
		if binErr != nil {
			return
		}
		binPath = filepath.Join(binDir, "sn-workbench")
		cmd := exec.Command("go", "build", "-o", binPath, "./cmd/sn-workbench")
		cmd.Dir = filepath.Join(root, "apps")
		if out, err := cmd.CombinedOutput(); err != nil {
			binErr = fmt.Errorf("构建 sn-workbench 失败：%v\n%s", err, out)
		}
	})
	if binErr != nil {
		t.Fatal(binErr)
	}
	return binPath
}

// RunMain 运行测试并删除 Binary 构建的文件，供 TestMain 使用：os.Exit(testutil.RunMain(m))。
func RunMain(m *testing.M) int {
	code := m.Run()
	if binDir != "" {
		os.RemoveAll(binDir)
	}
	return code
}

// WriteConfig 把 cfg 写成 dataDir/config.yaml（目录不存在时以 0700 创建）。
func WriteConfig(t testing.TB, dataDir string, cfg map[string]any) string {
	t.Helper()
	if err := os.MkdirAll(dataDir, 0o700); err != nil {
		t.Fatal(err)
	}
	data, err := yaml.Marshal(cfg)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dataDir, "config.yaml")
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

// BaseConfig 返回测试用的配置：TCP 用随机端口（tcp 为 false 时不开），工作区根目录为 workspace，root_dir 为仓库根目录。
func BaseConfig(t testing.TB, tcp bool, workspace string) map[string]any {
	addr := ""
	if tcp {
		addr = "127.0.0.1:0"
	}
	return map[string]any{
		"listen":          map[string]any{"tcp": addr},
		"workspace_roots": []string{workspace},
		"root_dir":        RepoRoot(t),
	}
}

// UnixClient 返回通过 Unix socket 访问服务的 HTTP 客户端，请求地址写 http://local/...。
func UnixClient(socket string) *http.Client {
	return &http.Client{
		Timeout: 30 * time.Second,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				var d net.Dialer
				return d.DialContext(ctx, "unix", socket)
			},
		},
	}
}

// Server 是进程内运行的服务。
type Server struct {
	App       *app.App
	DataDir   string
	Home      string
	Workspace string
	Socket    string
	// TCPURL 是 http://127.0.0.1:<端口>；没有开 TCP 时为空。
	TCPURL string
	Token  string
	// Unix 通过 Unix socket 访问，请求地址写 http://local/...。
	Unix *http.Client

	cancel context.CancelFunc
	done   chan error
}

// ServerOptions 是 StartServer 的参数。
type ServerOptions struct {
	// TCP 为 true 时在 127.0.0.1 的随机端口上开 TCP。
	TCP bool
	// Config 覆盖 BaseConfig 的顶层字段。
	Config map[string]any
	// Setup 在监听之前调用（注册操作、退出回调等）。
	Setup func(*app.App) error
	// Logger 为 nil 时把服务日志写到 t.Log。
	Logger *slog.Logger
}

// StartServer 在临时数据目录里启动进程内的服务，测试结束时优雅退出。
func StartServer(t testing.TB, opts ServerOptions) *Server {
	t.Helper()
	base := ShortTempDir(t)
	s := &Server{
		DataDir:   filepath.Join(base, "data"),
		Home:      filepath.Join(base, "home"),
		Workspace: filepath.Join(base, "ws"),
		done:      make(chan error, 1),
	}
	for _, d := range []string{s.Home, s.Workspace} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	cfg := BaseConfig(t, opts.TCP, s.Workspace)
	for k, v := range opts.Config {
		cfg[k] = v
	}
	WriteConfig(t, s.DataDir, cfg)
	logger := opts.Logger
	if logger == nil {
		logger = slog.New(slog.NewTextHandler(testWriter{t}, &slog.HandlerOptions{Level: slog.LevelDebug}))
	}
	ctx, cancel := context.WithCancel(context.Background())
	s.cancel = cancel
	a, err := app.New(ctx, app.Options{
		DataDir:    s.DataDir,
		Getenv:     func(string) string { return "" },
		HomeDir:    s.Home,
		Executable: filepath.Join(RepoRoot(t), "bin", "sn-workbench"),
		Version:    "test",
		Logger:     logger,
	})
	if err != nil {
		cancel()
		t.Fatal(err)
	}
	if opts.Setup != nil {
		if err := opts.Setup(a); err != nil {
			a.Shutdown(context.Background())
			cancel()
			t.Fatal(err)
		}
	}
	if err := a.Listen(!opts.TCP); err != nil {
		a.Shutdown(context.Background())
		cancel()
		t.Fatal(err)
	}
	s.App, s.Socket, s.Token = a, a.SocketPath(), a.Token
	if addr := a.TCPAddr(); addr != "" {
		s.TCPURL = "http://" + addr
	}
	s.Unix = UnixClient(s.Socket)
	go func() { s.done <- a.Serve(ctx) }()
	t.Cleanup(func() { s.Stop(t) })
	return s
}

// Stop 让服务优雅退出并等待完成。可以重复调用。
func (s *Server) Stop(t testing.TB) {
	if s.cancel == nil {
		return
	}
	s.cancel()
	s.cancel = nil
	select {
	case err := <-s.done:
		if err != nil {
			t.Errorf("服务退出出错：%v", err)
		}
	case <-time.After(app.ShutdownTimeout + 5*time.Second):
		t.Error("服务没有按时退出")
	}
}

// Paths 返回数据目录里各文件的位置。
func (s *Server) Paths() config.Paths { return config.NewPaths(s.DataDir) }

// testWriter 把日志写到 t.Log。测试结束后写入的日志会被丢弃。
type testWriter struct{ t testing.TB }

func (w testWriter) Write(p []byte) (int, error) {
	defer func() { recover() }() // 测试结束后调用 t.Log 会 panic
	w.t.Log(strings.TrimRight(string(p), "\n"))
	return len(p), nil
}

var _ io.Writer = testWriter{}
