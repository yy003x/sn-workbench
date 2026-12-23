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

// BaseConfig 返回测试用的配置：TCP 用随机端口（tcp 为 false 时不开），工作区根目录为 workspace，root_dir 为仓库根目录，
// 执行器注册表为 TestRegistry 生成的测试注册表（放在测试的临时目录里），测试不会启动真实的执行器。
func BaseConfig(t testing.TB, tcp bool, workspace string) map[string]any {
	dir := t.TempDir()
	return baseConfig(t, tcp, workspace, TestRegistry(t, dir, RegistryOptions{MockState: filepath.Join(dir, "mock-state")}))
}

func baseConfig(t testing.TB, tcp bool, workspace, registry string) map[string]any {
	addr := ""
	if tcp {
		addr = "127.0.0.1:0"
	}
	return map[string]any{
		"listen":          map[string]any{"tcp": addr},
		"workspace_roots": []string{workspace},
		"root_dir":        RepoRoot(t),
		"agents_file":     registry,
	}
}

// MockAgentScript 返回 TypeScript mock 执行器的入口（make build-agents 的产物）。
func MockAgentScript(t testing.TB) string {
	return filepath.Join(RepoRoot(t), "agents", "typescript", "mock", "dist", "main.js")
}

// PyExampleAgent 返回 Python 示例执行器（make setup 的产物）。
func PyExampleAgent(t testing.TB) string {
	return filepath.Join(RepoRoot(t), "agents", "python", ".venv", "bin", "snw-example-agent")
}

// RequireAgents 检查测试执行器（mock 和 pyexample）和 node 是否就绪；缺少时让测试失败（不跳过），
// 提示先运行 make setup 和 make build-agents。
func RequireAgents(t testing.TB) {
	t.Helper()
	for _, p := range []string{MockAgentScript(t), PyExampleAgent(t)} {
		if _, err := os.Stat(p); err != nil {
			t.Fatalf("找不到测试执行器 %s：先在仓库根目录运行 make setup 和 make build-agents", p)
		}
	}
	if _, err := exec.LookPath("node"); err != nil {
		t.Fatal("PATH 里找不到 node：先安装 Node.js 并运行 make setup")
	}
}

// RegistryOptions 是 TestRegistry 的参数。
type RegistryOptions struct {
	// MockState 是 mock 的状态目录（SNW_MOCK_STATE_DIR），calls.jsonl 和会话状态都在这里。
	MockState string
	// MockEnv 是 mock 额外固定设置的环境变量，例如 SNW_MOCK_NO_RESUME=1。
	MockEnv map[string]string
}

// TestRegistry 生成执行计划 §5 的测试注册表并写到 dir/agents.yaml，返回路径：
//   - mock：node <root>/agents/typescript/mock/dist/main.js，权限档 read-only→plan、workspace-write→acceptEdits、
//     ask→default、full-access→default；
//   - pyexample：<root>/agents/python/.venv/bin/snw-example-agent，read-only、workspace-write、ask 三档，不设 acp_mode。
func TestRegistry(t testing.TB, dir string, opts RegistryOptions) string {
	t.Helper()
	set := map[string]string{}
	if opts.MockState != "" {
		set["SNW_MOCK_STATE_DIR"] = opts.MockState
	}
	for k, v := range opts.MockEnv {
		set[k] = v
	}
	reg := map[string]any{"agents": []map[string]any{
		{
			"id":      "mock",
			"name":    "Mock",
			"command": "node",
			"args":    []string{MockAgentScript(t)},
			"env":     map[string]any{"set": set},
			"modes": map[string]any{
				"read-only":       map[string]any{"acp_mode": "plan"},
				"workspace-write": map[string]any{"acp_mode": "acceptEdits"},
				"ask":             map[string]any{"acp_mode": "default"},
				"full-access":     map[string]any{"acp_mode": "default"},
			},
			"isolation":    "partial",
			"install_hint": "make setup && make build-agents",
		},
		{
			"id":      "pyexample",
			"name":    "Python example",
			"command": PyExampleAgent(t),
			"modes": map[string]any{
				"read-only":       map[string]any{},
				"workspace-write": map[string]any{},
				"ask":             map[string]any{},
			},
			"isolation":    "partial",
			"install_hint": "make setup",
		},
	}}
	data, err := yaml.Marshal(reg)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "agents.yaml")
	if err := os.WriteFile(path, data, 0o644); err != nil {
		t.Fatal(err)
	}
	return path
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
	// Registry 是测试注册表的路径；MockState 是 mock 的状态目录（calls.jsonl 在这里）。
	Registry  string
	MockState string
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
	// Agents 是测试注册表的选项（MockState 由 StartServer 设置）。
	Agents RegistryOptions
	// Restart 不为 nil 时复用这个（已经停止的）服务的数据目录、HOME、工作区和注册表，不重写 config.yaml，
	// 用来模拟重启。
	Restart *Server
}

// StartServer 在临时数据目录里启动进程内的服务（接上会话管理器，执行器用测试注册表），测试结束时优雅退出。
func StartServer(t testing.TB, opts ServerOptions) *Server {
	t.Helper()
	s := &Server{done: make(chan error, 1)}
	if prev := opts.Restart; prev != nil {
		s.DataDir, s.Home, s.Workspace, s.Registry, s.MockState = prev.DataDir, prev.Home, prev.Workspace, prev.Registry, prev.MockState
	} else {
		base := ShortTempDir(t)
		s.DataDir = filepath.Join(base, "data")
		s.Home = filepath.Join(base, "home")
		s.Workspace = filepath.Join(base, "ws")
		s.MockState = filepath.Join(base, "mock-state")
		for _, d := range []string{s.Home, s.Workspace} {
			if err := os.MkdirAll(d, 0o755); err != nil {
				t.Fatal(err)
			}
		}
		agentsOpts := opts.Agents
		agentsOpts.MockState = s.MockState
		s.Registry = TestRegistry(t, filepath.Join(base, "agents"), agentsOpts)
		cfg := baseConfig(t, opts.TCP, s.Workspace, s.Registry)
		for k, v := range opts.Config {
			cfg[k] = v
		}
		WriteConfig(t, s.DataDir, cfg)
	}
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
		Environ:    func() []string { return Env(s.Home) },
	})
	if err != nil {
		cancel()
		t.Fatal(err)
	}
	if err := app.WireSessions(a); err != nil {
		a.Shutdown(context.Background())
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
