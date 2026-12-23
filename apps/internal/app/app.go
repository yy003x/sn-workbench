//go:build unix

// Package app 组装服务：数据目录、配置、存储、事件、工作区和 HTTP API，负责监听、运行和优雅退出。
//
// 生命周期：New（准备，独占数据目录）→ Listen（Unix socket 和 TCP，写 endpoint.json）→ Serve（直到 ctx 结束）
// → Shutdown（停止接受新连接 → OnShutdown 回调 → 结束长连接 → 写完事件 → 删除 socket、endpoint.json、server.pid
// → 关闭数据库）。Run 把这些串起来，供 serve 子命令使用。
package app

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"sync"
	"syscall"
	"time"

	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/events"
	"sn-workbench/apps/internal/httpapi"
	"sn-workbench/apps/internal/session"
	"sn-workbench/apps/internal/store"
	"sn-workbench/apps/internal/supervisor"
	"sn-workbench/apps/internal/workspace"
)

// ErrAlreadyRunning 表示同一个数据目录（或同一个 socket）已有服务在运行。
var ErrAlreadyRunning = errors.New("服务已在运行")

// 退出和清理的时限。
const (
	// ShutdownTimeout 是优雅退出的时限，超过后强制关闭剩余连接。它小于 stop 等待的 15 秒，
	// 保证 stop 发 SIGKILL 之前服务已经删掉 socket、endpoint.json 和 server.pid。
	// OnShutdown 回调拿到的 ctx 带这个时限。
	ShutdownTimeout = 12 * time.Second
	// ResidualGrace 是清理残留进程时 SIGTERM 到 SIGKILL 的间隔（执行计划 §10）。
	ResidualGrace = 5 * time.Second
)

// Options 是启动服务所需的输入。
type Options struct {
	// DataDir 是数据目录的绝对路径（见 config.ResolveDataDir）。
	DataDir string
	// ConfigFlag 是 --config 参数的值。
	ConfigFlag string
	// Getenv 为 nil 时用 os.Getenv。
	Getenv func(string) string
	// HomeDir 为空时用 os.UserHomeDir。
	HomeDir string
	// Executable 为空时用 os.Executable。
	Executable string
	// NoTCP 为 true 时不开 TCP 监听（serve --no-tcp）。
	NoTCP bool
	// Version 是可执行文件的版本。
	Version string
	// Logger 为 nil 时写到 os.Stderr。
	Logger *slog.Logger
	// Setup 在 New 之后、Listen 之前调用（Run 使用），用来注册更多操作和退出回调。serve 用 WireSessions。
	Setup func(*App) error
	// Environ 返回执行器进程继承的环境（再按 agent_env.allow 过滤），为 nil 时用 os.Environ。
	Environ func() []string
}

// App 是一个运行中的服务实例。
type App struct {
	Config    *config.Config
	Paths     config.Paths
	Logger    *slog.Logger
	Store     *store.DB
	Bus       *events.Bus
	Roots     *workspace.Roots
	HTTP      *httpapi.Server
	Version   string
	StartedAt time.Time
	// Token 是 TCP 认证用的 token。
	Token string
	// Sessions 是会话管理器，WireSessions 之后才有。
	Sessions *session.Manager

	environ func() []string

	lock       *os.File
	unixLn     net.Listener
	tcpLn      net.Listener
	servers    []*http.Server
	newConns   newConns
	baseCtx    context.Context
	cancelBase context.CancelFunc

	mu         sync.Mutex
	onShutdown []func(context.Context)
	closeOnce  sync.Once
	closeErr   error
}

// New 准备服务：创建数据目录、加载配置、独占数据目录、清理残留的执行器进程、打开数据库。
// 返回错误时已释放全部资源。
func New(ctx context.Context, opts Options) (_ *App, err error) {
	if opts.Logger == nil {
		opts.Logger = slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))
	}
	if opts.Getenv == nil {
		opts.Getenv = os.Getenv
	}
	log := opts.Logger
	warnings, err := config.EnsureDataDir(opts.DataDir)
	if err != nil {
		return nil, err
	}
	for _, w := range warnings {
		log.Warn(w)
	}
	cfg, err := config.Load(config.LoadOptions{
		DataDir: opts.DataDir, ConfigFlag: opts.ConfigFlag, Getenv: opts.Getenv, HomeDir: opts.HomeDir, Executable: opts.Executable,
	})
	if err != nil {
		return nil, err
	}
	a := &App{
		Config:    cfg,
		Paths:     config.NewPaths(opts.DataDir),
		Logger:    log,
		Version:   opts.Version,
		StartedAt: time.Now().UTC(),
		environ:   opts.Environ,
	}
	if a.environ == nil {
		a.environ = os.Environ
	}
	defer func() {
		if err != nil {
			a.release()
		}
	}()
	if a.lock, err = lockDataDir(opts.DataDir); err != nil {
		return nil, err
	}
	if err := checkStaleSocket(cfg.SocketPath); err != nil {
		return nil, err
	}
	if a.Token, err = config.EnsureToken(a.Paths.Token); err != nil {
		return nil, err
	}
	if a.Store, err = store.Open(ctx, a.Paths.DB); err != nil {
		return nil, err
	}
	a.cleanupResidual(ctx)
	a.Bus = events.NewBus(a.Store, events.Options{Logger: log})
	home := opts.HomeDir
	if home == "" {
		home, _ = os.UserHomeDir()
	}
	if a.Roots, err = workspace.NewRoots(cfg.WorkspaceRoots, home); err != nil {
		return nil, err
	}
	a.baseCtx, a.cancelBase = context.WithCancel(context.Background())
	a.HTTP = httpapi.New(httpapi.Deps{
		Config:    cfg,
		Version:   opts.Version,
		StartedAt: a.StartedAt,
		Token:     a.Token,
		Store:     a.Store,
		Bus:       a.Bus,
		Roots:     a.Roots,
		Logger:    log,
		TCPAddr:   a.TCPAddr,
	})
	return a, nil
}

// lockDataDir 对数据目录加独占的 flock，防止两个服务同时使用同一个数据目录。进程退出时自动释放。
func lockDataDir(dir string) (*os.File, error) {
	f, err := os.Open(dir)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		f.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, fmt.Errorf("%w：数据目录 %s 正被另一个服务使用", ErrAlreadyRunning, dir)
		}
		return nil, fmt.Errorf("锁定数据目录失败：%w", err)
	}
	return f, nil
}

// checkStaleSocket 检查 socket 路径：不存在就好；是 socket 且连得上说明已有服务在运行；连不上就删除残留。
func checkStaleSocket(path string) error {
	fi, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if fi.Mode()&os.ModeSocket == 0 {
		return fmt.Errorf("%s 已存在且不是 socket，请检查 listen.unix 配置", path)
	}
	conn, err := net.DialTimeout("unix", path, time.Second)
	if err == nil {
		conn.Close()
		return fmt.Errorf("%w：%s 可以连接", ErrAlreadyRunning, path)
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("删除残留的 socket 失败：%w", err)
	}
	return nil
}

// cleanupResidual 清理上次运行留下的执行器进程（执行计划 §10），然后清空 processes 表。
func (a *App) cleanupResidual(ctx context.Context) {
	procs, err := a.Store.ListProcesses(ctx)
	if err != nil {
		a.Logger.Error("读取进程记录失败", "err", err)
		return
	}
	if len(procs) == 0 {
		return
	}
	records := make([]supervisor.Record, len(procs))
	for i, p := range procs {
		records[i] = supervisor.Record{PID: p.PID, PGID: p.PGID, StartedAt: p.StartedAt, Command: p.Command}
	}
	for i, res := range supervisor.CleanupResidual(ctx, records, ResidualGrace) {
		// 会话的执行器进程记 session，能力探测的进程记 probe_agent。
		owner := slog.String("session", procs[i].SessionID)
		if procs[i].SessionID == "" {
			owner = slog.String("probe_agent", procs[i].ProbeAgent)
		}
		if res.Signaled {
			a.Logger.Warn("已结束残留的执行器进程", owner, "pid", res.Record.PID, "sigkill", res.Killed)
		} else {
			a.Logger.Info("跳过残留进程记录", owner, "pid", res.Record.PID, "reason", res.Reason)
		}
	}
	err = a.Store.Write(ctx, func(tx *store.Tx) error {
		for _, p := range procs {
			if err := tx.DeleteProcessRow(ctx, p.ID, p.PID); err != nil {
				return err
			}
		}
		return nil
	})
	if err != nil {
		a.Logger.Error("删除进程记录失败", "err", err)
	}
}

// newConns 记录已接受、但还没读到第一个请求的连接（http.StateNew）。
type newConns struct {
	mu    sync.Mutex
	conns map[net.Conn]struct{}
}

// track 用作 http.Server.ConnState。
func (n *newConns) track(c net.Conn, state http.ConnState) {
	n.mu.Lock()
	defer n.mu.Unlock()
	if state == http.StateNew {
		if n.conns == nil {
			n.conns = map[net.Conn]struct{}{}
		}
		n.conns[c] = struct{}{}
		return
	}
	delete(n.conns, c)
}

// closeAll 关闭这些连接。
func (n *newConns) closeAll() {
	n.mu.Lock()
	defer n.mu.Unlock()
	for c := range n.conns {
		c.Close()
	}
}

// Listen 打开 Unix socket（0600）和 TCP（loopback，可关闭），然后写入 endpoint.json。
func (a *App) Listen(noTCP bool) error {
	ln, err := listenUnix(a.Config.SocketPath)
	if err != nil {
		return err
	}
	a.unixLn = ln
	if addr := a.Config.Listen.TCP; addr != "" && !noTCP {
		tcp, err := net.Listen("tcp", addr)
		if err != nil {
			return fmt.Errorf("监听 TCP %s 失败（端口被占用时可在配置里改 listen.tcp，或用 --no-tcp）：%w", addr, err)
		}
		a.tcpLn = tcp
	}
	ep := config.Endpoint{
		Unix:      a.Config.SocketPath,
		TCP:       a.TCPAddr(),
		PID:       os.Getpid(),
		Version:   a.Version,
		StartedAt: a.StartedAt.Format(time.RFC3339),
	}
	if err := config.WriteEndpoint(a.Paths.Endpoint, ep); err != nil {
		return fmt.Errorf("写入 endpoint.json 失败：%w", err)
	}
	return nil
}

func listenUnix(path string) (net.Listener, error) {
	var ln net.Listener
	var err error
	if privateDir(filepath.Dir(path)) {
		// 父目录只有自己能进（默认的数据目录就是 0700）：别人连不上，监听后再 chmod 即可，不用动 umask。
		ln, err = net.Listen("unix", path)
	} else {
		// 父目录别人也能进：临时把 umask 设为 0177，socket 一创建就是 0600。umask 是进程级的，
		// 会影响这期间创建的文件和启动的子进程；WithUmask 保证这期间不会启动执行器进程。
		supervisor.WithUmask(0o177, func() { ln, err = net.Listen("unix", path) })
	}
	if err != nil {
		return nil, fmt.Errorf("监听 Unix socket %s 失败：%w", path, err)
	}
	ln.(*net.UnixListener).SetUnlinkOnClose(false) // 退出时由 Shutdown 删除，确保只删自己的
	if err := os.Chmod(path, 0o600); err != nil {
		ln.Close()
		return nil, err
	}
	return ln, nil
}

// privateDir 报告目录是否属于当前用户且组和其他人都没有任何权限。
func privateDir(dir string) bool {
	fi, err := os.Stat(dir)
	if err != nil || !fi.IsDir() || fi.Mode().Perm()&0o077 != 0 {
		return false
	}
	st, ok := fi.Sys().(*syscall.Stat_t)
	return ok && int(st.Uid) == os.Getuid()
}

// TCPAddr 返回实际的 TCP 监听地址；没有开 TCP 时为空字符串。
func (a *App) TCPAddr() string {
	if a.tcpLn == nil {
		return ""
	}
	return a.tcpLn.Addr().String()
}

// SocketPath 返回 Unix socket 的路径。
func (a *App) SocketPath() string { return a.Config.SocketPath }

// OnShutdown 注册退出时的回调。回调在停止接受新连接之后、结束长连接和关闭数据库之前执行，
// 按注册的逆序调用（例如会话管理器在这里中断运行中的轮次、关闭执行器进程）。
func (a *App) OnShutdown(fn func(ctx context.Context)) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.onShutdown = append(a.onShutdown, fn)
}

// Serve 处理请求，直到 ctx 结束或某个监听出错，然后优雅退出。
func (a *App) Serve(ctx context.Context) error {
	if a.unixLn == nil {
		return errors.New("还没有调用 Listen")
	}
	errc := make(chan error, 2)
	serve := func(t httpapi.Transport, ln net.Listener) {
		srv := a.HTTP.HTTPServer(t, a.baseCtx)
		srv.ConnState = a.newConns.track
		a.mu.Lock()
		a.servers = append(a.servers, srv)
		a.mu.Unlock()
		go func() {
			if err := srv.Serve(ln); err != nil && !errors.Is(err, http.ErrServerClosed) {
				errc <- fmt.Errorf("%s 监听出错：%w", t, err)
			}
		}()
	}
	serve(httpapi.TransportUnix, a.unixLn)
	if a.tcpLn != nil {
		serve(httpapi.TransportTCP, a.tcpLn)
	}
	a.Logger.Info("服务已启动", "version", a.Version, "pid", os.Getpid(), "unix", a.Config.SocketPath,
		"tcp", a.TCPAddr(), "data_dir", a.Paths.DataDir)
	var serveErr error
	select {
	case <-ctx.Done():
		a.Logger.Info("收到退出信号，开始退出")
	case serveErr = <-errc:
		a.Logger.Error("监听出错，开始退出", "err", serveErr)
	}
	sctx, cancel := context.WithTimeout(context.Background(), ShutdownTimeout)
	defer cancel()
	if err := a.Shutdown(sctx); err != nil && serveErr == nil {
		serveErr = err
	}
	return serveErr
}

// Shutdown 优雅退出（执行计划 §10）：停止接受新连接 → OnShutdown 回调 → 结束 SSE 等长连接 →
// 写完事件 → 删除 socket、endpoint.json、server.pid → 关闭数据库。可以重复调用。
func (a *App) Shutdown(ctx context.Context) error {
	a.closeOnce.Do(func() { a.closeErr = a.shutdown(ctx) })
	return a.closeErr
}

func (a *App) shutdown(ctx context.Context) error {
	// 1. 停止接受新连接，空闲连接立即关闭；活跃的请求继续处理。
	a.mu.Lock()
	servers := a.servers
	a.mu.Unlock()
	var wg sync.WaitGroup
	for _, srv := range servers {
		wg.Go(func() {
			if err := srv.Shutdown(ctx); err != nil {
				srv.Close()
			}
		})
	}
	// Serve 之前出错时，监听器还没有交给 http.Server。
	if len(servers) == 0 {
		for _, ln := range []net.Listener{a.unixLn, a.tcpLn} {
			if ln != nil {
				ln.Close()
			}
		}
	}
	// 2. 回调（会话管理器中断轮次、关闭执行器），这时等待中的请求还能拿到最终状态。
	a.mu.Lock()
	hooks := a.onShutdown
	a.mu.Unlock()
	for i := len(hooks) - 1; i >= 0; i-- {
		hooks[i](ctx)
	}
	a.Logger.Debug("退出回调已完成")
	// 3. 结束 SSE 和其他长连接，等 HTTP 服务退出。还没发来请求的连接（浏览器的预连接等）直接关闭：
	// http.Server.Shutdown 对这种连接要等 5 秒才当作空闲。
	if a.cancelBase != nil {
		a.cancelBase()
	}
	a.newConns.closeAll()
	wg.Wait()
	a.Logger.Debug("HTTP 服务已退出")
	// 4-6. 写完事件，删除文件，关闭数据库，释放数据目录。
	a.release()
	a.Logger.Info("服务已退出")
	return nil
}

// release 释放 New 和 Listen 占用的资源，删除本进程创建的 socket、endpoint.json 和 server.pid。
func (a *App) release() {
	if a.Bus != nil {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		if err := a.Bus.Close(ctx); err != nil {
			a.Logger.Error("写入剩余事件超时", "err", err)
		}
		cancel()
	}
	if a.unixLn != nil {
		a.unixLn.Close()
		os.Remove(a.Config.SocketPath)
		a.unixLn = nil
	}
	if a.tcpLn != nil {
		a.tcpLn.Close()
		a.tcpLn = nil
	}
	pid := os.Getpid()
	if err := config.RemoveIfPID(a.Paths.Endpoint, pid); err != nil {
		a.Logger.Warn("删除 endpoint.json 失败", "err", err)
	}
	if err := config.RemoveIfPID(a.Paths.PID, pid); err != nil {
		a.Logger.Warn("删除 server.pid 失败", "err", err)
	}
	if a.Store != nil {
		if err := a.Store.Close(); err != nil {
			a.Logger.Error("关闭数据库失败", "err", err)
		}
		a.Store = nil
	}
	if a.lock != nil {
		a.lock.Close() // 关闭文件即释放 flock
		a.lock = nil
	}
}

// Run 是 serve 子命令：启动服务，直到收到 SIGTERM 或 SIGINT，然后优雅退出。
// 第二次收到信号时按默认行为立即结束进程。
func Run(ctx context.Context, opts Options) error {
	ctx, stop := signal.NotifyContext(ctx, syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	go func() {
		<-ctx.Done()
		stop()
	}()
	a, err := New(ctx, opts)
	if err != nil {
		return err
	}
	if opts.Setup != nil {
		if err := opts.Setup(a); err != nil {
			a.Shutdown(context.Background())
			return err
		}
	}
	if err := a.Listen(opts.NoTCP); err != nil {
		a.Shutdown(context.Background())
		return err
	}
	return a.Serve(ctx)
}

// NewLogger 返回服务日志：文本格式，写到 w。
func NewLogger(w io.Writer, level slog.Level) *slog.Logger {
	return slog.New(slog.NewTextHandler(w, &slog.HandlerOptions{Level: level}))
}
