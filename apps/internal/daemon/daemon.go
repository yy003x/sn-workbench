//go:build unix

// Package daemon 实现管理后台服务的子命令：start、stop、restart、status、logs、open、doctor（执行计划 §11）。
//
// 判断服务是否在运行：读取 endpoint.json（没有时用配置里的 socket 路径），通过 Unix socket 请求 /api/health。
package daemon

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/config"
)

// 子命令的时限。
const (
	// StartTimeout 是 start 等待 /api/health 正常的最长时间。
	StartTimeout = 10 * time.Second
	// StopTimeout 是 stop 发 SIGTERM 后等待退出的最长时间，超过后发 SIGKILL。
	StopTimeout = 15 * time.Second
	// startLogTail 是 start 失败时打印的日志行数。
	startLogTail = 20
)

// 退出码。
const (
	ExitOK         = 0
	ExitError      = 1
	ExitUsage      = 2
	ExitNotRunning = 3
)

// Env 是子命令的运行环境。
type Env struct {
	// DataDir 是数据目录的绝对路径（已按 --data-dir、SN_WORKBENCH_HOME、默认值确定）。
	DataDir string
	// ConfigFlag 是 --config 参数的原值。
	ConfigFlag string
	// Executable 是 sn-workbench 可执行文件的路径，start 用它拉起 serve。
	Executable string
	Stdout     io.Writer
	Stderr     io.Writer
	// Getenv 为 nil 时用 os.Getenv。
	Getenv func(string) string
	// HomeDir 为空时用 os.UserHomeDir。
	HomeDir string
	// Version 是可执行文件的版本。
	Version string
	// OpenBrowser 打开网址；为 nil 时用 macOS 的 open 或 Linux 的 xdg-open。
	OpenBrowser func(url string) error
}

func (e Env) getenv(k string) string {
	if e.Getenv == nil {
		return os.Getenv(k)
	}
	return e.Getenv(k)
}

func (e Env) home() string {
	if e.HomeDir != "" {
		return e.HomeDir
	}
	h, _ := os.UserHomeDir()
	return h
}

func (e Env) paths() config.Paths { return config.NewPaths(e.DataDir) }

// LoadConfig 按 §4 的顺序加载配置。
func (e Env) LoadConfig() (*config.Config, error) {
	return config.Load(config.LoadOptions{
		DataDir: e.DataDir, ConfigFlag: e.ConfigFlag, Getenv: e.Getenv, HomeDir: e.home(), Executable: e.Executable,
	})
}

// globalArgs 返回在提示里或拉起 serve 时需要带上的全局参数：数据目录不是默认值、或指定了配置文件时才带。
func (e Env) globalArgs(always bool) []string {
	var args []string
	def, _ := config.ResolveDataDir("", func(string) string { return "" }, e.home())
	if always || e.DataDir != def {
		args = append(args, "--data-dir", e.DataDir)
	}
	if e.ConfigFlag != "" {
		cfg := e.ConfigFlag
		if abs, err := filepath.Abs(config.ExpandHome(cfg, e.home())); err == nil {
			cfg = abs
		}
		args = append(args, "--config", cfg)
	}
	return args
}

// hint 返回带上必要全局参数的命令示例，例如「sn-workbench --data-dir /x open」。
func (e Env) hint(sub ...string) string {
	parts := append([]string{"sn-workbench"}, e.globalArgs(false)...)
	for i, p := range parts {
		if strings.ContainsAny(p, " \t'\"") {
			parts[i] = "'" + strings.ReplaceAll(p, "'", `'\''`) + "'"
		}
	}
	return strings.Join(append(parts, sub...), " ")
}

// State 是服务的运行状态。
type State struct {
	Running bool
	// Socket 是探测用的 socket 路径。
	Socket string
	// Endpoint 是 endpoint.json 的内容；文件不存在时为 nil。
	Endpoint *config.Endpoint
	// Health 是 /api/health 的响应；不在运行时为 nil。
	Health *apitypes.Health
}

// PID 返回服务的进程号（来自 endpoint.json）；不知道时为 0。
func (s State) PID() int {
	if s.Endpoint == nil {
		return 0
	}
	return s.Endpoint.PID
}

// Probe 判断服务是否在运行。
func Probe(env Env) State {
	var st State
	if ep, err := config.ReadEndpoint(env.paths().Endpoint); err == nil {
		st.Endpoint = ep
		st.Socket = ep.Unix
	}
	if st.Socket == "" {
		if cfg, err := env.LoadConfig(); err == nil {
			st.Socket = cfg.SocketPath
		} else {
			st.Socket = env.paths().DefaultSocket
		}
	}
	h, err := health(st.Socket, 2*time.Second)
	if err == nil {
		st.Running, st.Health = true, h
	}
	return st
}

// UnixClient 返回通过 Unix socket 访问服务的 HTTP 客户端，请求地址写 http://local/...。
func UnixClient(socket string, timeout time.Duration) *http.Client {
	return &http.Client{
		Timeout: timeout,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				var d net.Dialer
				return d.DialContext(ctx, "unix", socket)
			},
		},
	}
}

func health(socket string, timeout time.Duration) (*apitypes.Health, error) {
	if socket == "" {
		return nil, errors.New("没有 socket 路径")
	}
	client := UnixClient(socket, timeout)
	defer client.CloseIdleConnections()
	resp, err := client.Get("http://local/api/health")
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("/api/health 返回 %d", resp.StatusCode)
	}
	var h apitypes.Health
	if err := json.NewDecoder(resp.Body).Decode(&h); err != nil {
		return nil, err
	}
	if !h.OK {
		return nil, errors.New("/api/health 返回 ok=false")
	}
	return &h, nil
}

// Start 在后台启动服务（执行计划 §11 的 start）。提示写到 Stdout，错误写到 Stderr。
func Start(env Env) int { return start(env, env.Stdout) }

// start 是 Start 的实现；out 是提示的去向（open 和 launch 拉起服务时写到 stderr）。
func start(env Env, out io.Writer) int {
	if st := Probe(env); st.Running {
		fmt.Fprintf(out, "已在运行（进程号 %d）\n", st.PID())
		printConnection(env, out, st.Socket, endpointTCP(st.Endpoint))
		return ExitOK
	}
	warnings, err := config.EnsureDataDir(env.DataDir)
	if err != nil {
		fmt.Fprintf(env.Stderr, "sn-workbench: %v\n", err)
		return ExitError
	}
	for _, w := range warnings {
		fmt.Fprintf(env.Stderr, "sn-workbench: 警告：%s\n", w)
	}
	cfg, err := env.LoadConfig()
	if err != nil {
		fmt.Fprintf(env.Stderr, "sn-workbench: 配置无效：%v\n", err)
		return ExitError
	}
	paths := env.paths()
	if _, err := config.RotateLog(paths.ServerLog, config.ServerLogMaxBytes); err != nil {
		fmt.Fprintf(env.Stderr, "sn-workbench: 轮转日志失败：%v\n", err)
	}
	logFile, err := config.OpenLogFile(paths.ServerLog)
	if err != nil {
		fmt.Fprintf(env.Stderr, "sn-workbench: 打开日志失败：%v\n", err)
		return ExitError
	}
	defer logFile.Close()
	fmt.Fprintf(logFile, "==== %s sn-workbench start ====\n", time.Now().Format(time.RFC3339))
	devNull, err := os.Open(os.DevNull)
	if err != nil {
		fmt.Fprintf(env.Stderr, "sn-workbench: %v\n", err)
		return ExitError
	}
	defer devNull.Close()

	exe := env.Executable
	if exe == "" {
		if exe, err = os.Executable(); err != nil {
			fmt.Fprintf(env.Stderr, "sn-workbench: 找不到可执行文件：%v\n", err)
			return ExitError
		}
	}
	cmd := exec.Command(exe, append(env.globalArgs(true), "serve")...)
	cmd.Dir = env.DataDir
	cmd.Stdin, cmd.Stdout, cmd.Stderr = devNull, logFile, logFile
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	if err := cmd.Start(); err != nil {
		fmt.Fprintf(env.Stderr, "sn-workbench: 启动服务失败：%v\n", err)
		return ExitError
	}
	pid := cmd.Process.Pid
	if err := config.WritePID(paths.PID, pid); err != nil {
		fmt.Fprintf(env.Stderr, "sn-workbench: 写入 server.pid 失败：%v\n", err)
	}
	exited := make(chan error, 1)
	go func() { exited <- cmd.Wait() }()

	deadline := time.Now().Add(StartTimeout)
	var failure string
	for {
		select {
		case err := <-exited:
			failure = fmt.Sprintf("服务启动后立即退出（%v）", err)
		default:
			if _, err := health(cfg.SocketPath, time.Second); err == nil {
				ep, _ := config.ReadEndpoint(paths.Endpoint)
				fmt.Fprintf(out, "已启动（进程号 %d）\n", pid)
				printConnection(env, out, cfg.SocketPath, endpointTCP(ep))
				fmt.Fprintf(out, "打开网页：%s\n", env.hint("open"))
				return ExitOK
			}
			if time.Now().After(deadline) {
				failure = fmt.Sprintf("%s 内 /api/health 没有正常返回", StartTimeout)
			}
		}
		if failure != "" {
			break
		}
		time.Sleep(100 * time.Millisecond)
	}
	// 失败：结束子进程（它是新会话的首进程，进程组号等于进程号），删除 server.pid，打印日志最后几行。
	syscall.Kill(-pid, syscall.SIGKILL)
	select {
	case <-exited:
	case <-time.After(5 * time.Second):
	}
	config.RemoveIfPID(paths.PID, pid)
	fmt.Fprintf(env.Stderr, "sn-workbench: 启动失败：%s\n", failure)
	if lines, err := TailLines(paths.ServerLog, startLogTail); err == nil && len(lines) > 0 {
		fmt.Fprintf(env.Stderr, "日志最后 %d 行（%s）：\n", len(lines), paths.ServerLog)
		for _, l := range lines {
			fmt.Fprintln(env.Stderr, l)
		}
	}
	return ExitError
}

func endpointTCP(ep *config.Endpoint) string {
	if ep == nil {
		return ""
	}
	return ep.TCP
}

func printConnection(env Env, out io.Writer, socket, tcp string) {
	fmt.Fprintf(out, "  Unix socket：%s（免认证）\n", socket)
	if tcp != "" {
		fmt.Fprintf(out, "  TCP：http://%s（需要 Bearer token：%s）\n", tcp, env.paths().Token)
	} else {
		fmt.Fprintln(out, "  TCP：未开启")
	}
	fmt.Fprintf(out, "  日志：%s\n", env.paths().ServerLog)
	fmt.Fprintf(out, "  试一试：curl --unix-socket %s http://local/api/health\n", socket)
}

// Stop 停止后台服务（执行计划 §11 的 stop）。
func Stop(env Env) int { return stop(env, env.Stdout) }

func stop(env Env, out io.Writer) int {
	paths := env.paths()
	pid, source := 0, ""
	if p, err := config.ReadPID(paths.PID); err == nil {
		pid, source = p, "server.pid"
	} else if ep, err := config.ReadEndpoint(paths.Endpoint); err == nil {
		pid, source = ep.PID, "endpoint.json"
	}
	if pid > 0 {
		ok, err := isServeProcess(pid, env.DataDir)
		if err != nil {
			fmt.Fprintf(env.Stderr, "sn-workbench: 检查进程 %d 失败：%v\n", pid, err)
			return ExitError
		}
		if !ok {
			// 记录的进程已经不在，或进程号已被别的程序复用：清掉过期的文件。
			config.RemoveIfPID(paths.PID, pid)
			config.RemoveIfPID(paths.Endpoint, pid)
			pid = 0
		}
	}
	if pid == 0 {
		if st := Probe(env); st.Running {
			fmt.Fprintf(env.Stderr, "sn-workbench: 服务在运行（%s），但找不到它的进程号\n", st.Socket)
			return ExitError
		}
		fmt.Fprintln(out, "未运行")
		return ExitOK
	}
	if err := syscall.Kill(pid, syscall.SIGTERM); err != nil && !errors.Is(err, syscall.ESRCH) {
		fmt.Fprintf(env.Stderr, "sn-workbench: 向进程 %d 发送 SIGTERM 失败：%v\n", pid, err)
		return ExitError
	}
	if !waitExit(pid, StopTimeout) {
		fmt.Fprintf(env.Stderr, "sn-workbench: 进程 %d 在 %s 内没有退出，发送 SIGKILL\n", pid, StopTimeout)
		syscall.Kill(pid, syscall.SIGKILL)
		if !waitExit(pid, 5*time.Second) {
			fmt.Fprintf(env.Stderr, "sn-workbench: 无法结束进程 %d\n", pid)
			return ExitError
		}
		// 被强制结束的服务来不及清理自己的文件。
		cleanupAfterKill(env, pid)
	}
	config.RemoveIfPID(paths.PID, pid)
	fmt.Fprintf(out, "已停止（进程号 %d，来自 %s）\n", pid, source)
	return ExitOK
}

func cleanupAfterKill(env Env, pid int) {
	paths := env.paths()
	socket := paths.DefaultSocket
	if ep, err := config.ReadEndpoint(paths.Endpoint); err == nil && ep.PID == pid {
		socket = ep.Unix
	} else if cfg, err := env.LoadConfig(); err == nil {
		socket = cfg.SocketPath
	}
	if _, err := health(socket, time.Second); err != nil {
		if fi, err := os.Lstat(socket); err == nil && fi.Mode()&os.ModeSocket != 0 {
			os.Remove(socket)
		}
	}
	config.RemoveIfPID(paths.Endpoint, pid)
	config.RemoveIfPID(paths.PID, pid)
}

// waitExit 等进程退出（或变成僵尸进程）。是本进程的子进程时顺便回收。
func waitExit(pid int, timeout time.Duration) bool {
	deadline := time.Now().Add(timeout)
	for {
		var ws syscall.WaitStatus
		if wpid, _ := syscall.Wait4(pid, &ws, syscall.WNOHANG, nil); wpid == pid {
			return true
		}
		if !alive(pid) {
			return true
		}
		if time.Now().After(deadline) {
			return false
		}
		time.Sleep(50 * time.Millisecond)
	}
}

// alive 判断进程是否存在且不是僵尸进程。
func alive(pid int) bool {
	if err := syscall.Kill(pid, 0); err != nil && !errors.Is(err, syscall.EPERM) {
		return false
	}
	stat, err := psStatus(pid)
	return err != nil || !strings.HasPrefix(stat, "Z") && stat != ""
}

func psStatus(pid int) (string, error) {
	cmd := exec.Command("ps", "-o", "stat=", "-p", strconv.Itoa(pid))
	cmd.Env = []string{"LC_ALL=C", "LANG=C", "PATH=/bin:/usr/bin"}
	out, err := cmd.Output()
	if err != nil && errors.Is(syscall.Kill(pid, 0), syscall.ESRCH) {
		return "", nil
	}
	return strings.TrimSpace(string(out)), err
}

// serve 在监听期间独占数据目录。用该目录记录的 Unix socket 对端 PID 确认身份，
// 避免从 ps 的展示文本猜测参数边界或用 stop 的工作目录解析 serve 的相对路径。
func isServeProcess(pid int, dataDir string) (bool, error) {
	if pid <= 1 {
		return false, errors.New("无效的服务进程号")
	}
	dir, err := os.Open(dataDir)
	if err != nil {
		return false, err
	}
	defer dir.Close()
	if err := syscall.Flock(int(dir.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err == nil {
		return false, nil // 没有 serve 持有这个数据目录
	} else if !errors.Is(err, syscall.EWOULDBLOCK) {
		return false, err
	}
	ep, err := config.ReadEndpoint(config.NewPaths(dataDir).Endpoint)
	if err != nil {
		return false, err
	}
	if ep.PID != pid {
		return false, errors.New("server.pid 与 endpoint.json 的进程号不一致")
	}
	conn, err := net.DialTimeout("unix", ep.Unix, 2*time.Second)
	if err != nil {
		return false, err
	}
	defer conn.Close()
	raw, err := conn.(*net.UnixConn).SyscallConn()
	if err != nil {
		return false, err
	}
	var peer int
	if controlErr := raw.Control(func(fd uintptr) { peer, err = peerPID(int(fd)) }); controlErr != nil {
		return false, controlErr
	}
	if err != nil {
		return false, err
	}
	if peer != pid {
		return false, fmt.Errorf("Unix socket 对端进程号 %d 与记录不一致", peer)
	}
	return true, nil
}

// Restart 先 stop 再 start。
func Restart(env Env) int {
	if code := stop(env, env.Stdout); code != ExitOK {
		return code
	}
	return start(env, env.Stdout)
}
