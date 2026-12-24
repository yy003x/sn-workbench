//go:build unix

package daemon_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/daemon"
	"sn-workbench/apps/internal/testutil"
)

func TestMain(m *testing.M) { os.Exit(testutil.RunMain(m)) }

// cli 在临时数据目录和临时 HOME 下运行构建好的 sn-workbench。
type cli struct {
	t       *testing.T
	bin     string
	dataDir string
	home    string
	ws      string
	env     []string
}

func newCLI(t *testing.T, cfg func(map[string]any)) *cli {
	t.Helper()
	base := testutil.ShortTempDir(t)
	c := &cli{t: t, bin: testutil.Binary(t), dataDir: filepath.Join(base, "data"), home: filepath.Join(base, "home"), ws: filepath.Join(base, "ws")}
	for _, d := range []string{c.home, c.ws} {
		os.MkdirAll(d, 0o755)
	}
	conf := testutil.BaseConfig(t, true, c.ws)
	if cfg != nil {
		cfg(conf)
	}
	testutil.WriteConfig(t, c.dataDir, conf)
	c.env = testutil.Env(c.home)
	t.Cleanup(func() { c.run("stop") }) // 只停本测试启动的服务（数据目录是临时的）
	return c
}

func (c *cli) run(args ...string) (stdout, stderr string, code int) {
	c.t.Helper()
	cmd := exec.Command(c.bin, append([]string{"--data-dir", c.dataDir}, args...)...)
	cmd.Env = c.env
	var so, se bytes.Buffer
	cmd.Stdout, cmd.Stderr = &so, &se
	err := cmd.Run()
	code = 0
	if err != nil {
		var exitErr *exec.ExitError
		if !errors.As(err, &exitErr) {
			c.t.Fatalf("运行 %v 失败：%v", args, err)
		}
		code = exitErr.ExitCode()
	}
	return so.String(), se.String(), code
}

func (c *cli) paths() config.Paths { return config.NewPaths(c.dataDir) }

func gone(t *testing.T, path string) {
	t.Helper()
	if _, err := os.Lstat(path); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("%s 应已删除：%v", path, err)
	}
}

func realDataDirExists() bool {
	home, err := os.UserHomeDir()
	if err != nil {
		return false
	}
	_, err = os.Stat(filepath.Join(home, ".sn", "workbench"))
	return err == nil
}

// TestStartStatusOpenStop 是 start、status、open --print-url、stop 的冒烟测试。
func TestStartStatusOpenStop(t *testing.T) {
	realBefore := realDataDirExists()
	c := newCLI(t, nil)
	paths := c.paths()

	out, errOut, code := c.run("start")
	if code != 0 || !strings.Contains(out, "已启动") || !strings.Contains(out, "open") {
		t.Fatalf("start = %d\nstdout: %s\nstderr: %s", code, out, errOut)
	}
	pid, err := config.ReadPID(paths.PID)
	if err != nil {
		t.Fatalf("start 应写入 server.pid：%v", err)
	}
	ep, err := config.ReadEndpoint(paths.Endpoint)
	if err != nil || ep.PID != pid || ep.TCP == "" || strings.HasSuffix(ep.TCP, ":8790") {
		t.Fatalf("endpoint.json = %+v, %v", ep, err)
	}
	for path, want := range map[string]os.FileMode{c.dataDir: 0o700, paths.Token: 0o600, ep.Unix: 0o600, paths.Endpoint: 0o600, paths.PID: 0o600, paths.ServerLog: 0o600} {
		if fi, err := os.Stat(path); err != nil || fi.Mode().Perm() != want {
			t.Errorf("%s 权限应为 %#o：%v", path, want, err)
		}
	}
	resp, err := testutil.UnixClient(ep.Unix).Get("http://local/api/health")
	if err != nil || resp.StatusCode != 200 {
		t.Fatalf("通过 socket 访问 /api/health 失败：%v", err)
	}
	resp.Body.Close()

	out, _, code = c.run("status")
	if code != 0 || !strings.Contains(out, "运行中") || !strings.Contains(out, strconv.Itoa(pid)) || !strings.Contains(out, "运行中的轮次：0") {
		t.Errorf("status = %d %s", code, out)
	}
	out, _, code = c.run("status", "--json")
	var info daemon.StatusInfo
	if err := json.Unmarshal([]byte(out), &info); err != nil || code != 0 || !info.Running || info.PID != pid || info.TCP != ep.TCP ||
		info.RunningTurns == nil || *info.RunningTurns != 0 || info.DataDir != c.dataDir {
		t.Errorf("status --json = %d %s", code, out)
	}

	// open --print-url 只往 stdout 写一行网址。
	out, errOut, code = c.run("open", "--print-url")
	url := strings.TrimSuffix(out, "\n")
	if code != 0 || strings.Contains(url, "\n") || !strings.HasPrefix(url, "http://"+ep.TCP+"/auth?code=") || errOut != "" {
		t.Fatalf("open --print-url = %d stdout=%q stderr=%q", code, out, errOut)
	}
	client := &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err = client.Get(url)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusFound || len(resp.Cookies()) != 1 {
		t.Fatalf("登录网址 = %d %v", resp.StatusCode, resp.Cookies())
	}
	req, _ := http.NewRequest(http.MethodGet, "http://"+ep.TCP+"/api/config", nil)
	req.AddCookie(resp.Cookies()[0])
	resp, err = client.Do(req)
	if err != nil || resp.StatusCode != 200 {
		t.Fatalf("用 cookie 访问 /api/config 失败：%v %v", resp, err)
	}
	resp.Body.Close()

	out, _, code = c.run("start")
	if code != 0 || !strings.Contains(out, "已在运行") {
		t.Errorf("再次 start = %d %s", code, out)
	}
	out, _, code = c.run("logs", "--lines", "3")
	if n := strings.Count(out, "\n"); code != 0 || n == 0 || n > 3 {
		t.Errorf("logs --lines 3 = %d %q", code, out)
	}

	out, errOut, code = c.run("stop")
	if code != 0 || !strings.Contains(out, "已停止") {
		t.Fatalf("stop = %d %s %s", code, out, errOut)
	}
	for _, p := range []string{ep.Unix, paths.PID, paths.Endpoint} {
		gone(t, p)
	}
	if err := syscall.Kill(pid, 0); err == nil {
		t.Errorf("stop 之后进程 %d 仍然存在", pid)
	}
	out, _, code = c.run("status")
	if code != 3 || !strings.Contains(out, "未运行") {
		t.Errorf("stop 之后 status = %d %s", code, out)
	}
	out, _, code = c.run("status", "--json")
	if code != 3 || !strings.Contains(out, `"running": false`) {
		t.Errorf("stop 之后 status --json = %d %s", code, out)
	}
	out, _, code = c.run("stop")
	if code != 0 || !strings.Contains(out, "未运行") {
		t.Errorf("再次 stop = %d %s", code, out)
	}
	if _, err := os.Stat(filepath.Join(c.home, ".sn")); !errors.Is(err, os.ErrNotExist) {
		t.Error("指定了 --data-dir 时不应创建 $HOME/.sn")
	}
	if !realBefore && realDataDirExists() {
		t.Error("测试不应创建真实的 ~/.sn/workbench")
	}
}

func TestStopForegroundWithRelativeDataDir(t *testing.T) {
	c := newCLI(t, nil)
	base := filepath.Dir(c.dataDir)
	bin := filepath.Join(base, "bin with spaces", "sn-workbench")
	if err := os.Mkdir(filepath.Dir(bin), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(c.bin, bin); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(bin, "--data-dir", "./data", "serve", "--no-tcp")
	cmd.Dir, cmd.Env = base, c.env
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() {
		cmd.Process.Kill()
		cmd.Wait()
	}()
	deadline := time.Now().Add(daemon.StartTimeout)
	for {
		if ep, err := config.ReadEndpoint(c.paths().Endpoint); err == nil && ep.PID == cmd.Process.Pid {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("前台服务启动超时")
		}
		time.Sleep(25 * time.Millisecond)
	}
	if out, msg, code := c.run("stop"); code != 0 || !strings.Contains(out, "已停止") {
		t.Fatalf("stop = %d %s %s", code, out, msg)
	}
	gone(t, c.paths().Endpoint)
}

func TestOpenStartsServerAndRestart(t *testing.T) {
	c := newCLI(t, nil)
	out, errOut, code := c.run("open", "--print-url")
	if code != 0 || strings.Count(out, "\n") != 1 || !strings.Contains(out, "/auth?code=") || !strings.Contains(errOut, "已启动") {
		t.Fatalf("服务未运行时 open --print-url = %d stdout=%q stderr=%q", code, out, errOut)
	}
	pid1, _ := config.ReadPID(c.paths().PID)
	out, errOut, code = c.run("restart")
	pid2, _ := config.ReadPID(c.paths().PID)
	if code != 0 || !strings.Contains(out, "已停止") || !strings.Contains(out, "已启动") || pid1 == pid2 || pid2 == 0 {
		t.Fatalf("restart = %d (%d → %d) %s %s", code, pid1, pid2, out, errOut)
	}
}

func TestStartFailurePrintsLogTail(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0") // 占用一个端口
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	c := newCLI(t, func(cfg map[string]any) { cfg["listen"] = map[string]any{"tcp": ln.Addr().String()} })
	out, errOut, code := c.run("start")
	if code != 1 || !strings.Contains(errOut, "启动失败") || !strings.Contains(errOut, "日志最后") || !strings.Contains(errOut, "监听 TCP") {
		t.Fatalf("端口被占用时 start = %d\nstdout: %s\nstderr: %s", code, out, errOut)
	}
	gone(t, c.paths().PID)
	gone(t, c.paths().DefaultSocket)
	gone(t, c.paths().Endpoint)

	// 配置无效时直接报错，不拉起服务。
	testutil.WriteConfig(t, c.dataDir, map[string]any{"listen": map[string]any{"tcp": "0.0.0.0:1"}})
	_, errOut, code = c.run("start")
	if code != 1 || !strings.Contains(errOut, "配置无效") {
		t.Errorf("配置无效时 start = %d %s", code, errOut)
	}
}

// TestStopSparesForeignProcess：server.pid 里的进程号属于别的程序时，stop 不发信号，只清掉过期的文件。
func TestStopSparesForeignProcess(t *testing.T) {
	c := newCLI(t, nil)
	sleep := exec.Command("sleep", "60")
	if err := sleep.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() {
		sleep.Process.Kill()
		sleep.Wait()
	}()
	config.EnsureDataDir(c.dataDir)
	config.WritePID(c.paths().PID, sleep.Process.Pid)
	out, errOut, code := c.run("stop")
	if code != 0 || !strings.Contains(out, "未运行") {
		t.Errorf("stop = %d %s %s", code, out, errOut)
	}
	if err := sleep.Process.Signal(syscall.Signal(0)); err != nil {
		t.Fatal("stop 不应结束别的程序")
	}
	gone(t, c.paths().PID)
}

func TestDoctor(t *testing.T) {
	c := newCLI(t, nil)
	out, errOut, code := c.run("doctor", "--json")
	var report daemon.DoctorReport
	if err := json.Unmarshal([]byte(out), &report); err != nil || code != 0 || !report.OK {
		t.Fatalf("doctor --json = %d %s %s", code, out, errOut)
	}
	names := map[string]string{}
	for _, ch := range report.Checks {
		names[ch.Name] = ch.Status
	}
	for _, want := range []string{"数据目录", "配置", "socket 路径", "TCP 端口", "服务", "root_dir", "node", "uv", "执行器 mock"} {
		if _, ok := names[want]; !ok {
			t.Errorf("doctor 缺少检查项 %s：%v", want, names)
		}
	}
	if names["配置"] != daemon.CheckOK || names["socket 路径"] != daemon.CheckOK {
		t.Errorf("doctor = %s", out)
	}
	out, _, code = c.run("doctor")
	if code != 0 || !strings.Contains(out, "服务可以运行") {
		t.Errorf("doctor = %d %s", code, out)
	}
	testutil.WriteConfig(t, c.dataDir, map[string]any{"unknown_field": 1})
	out, _, code = c.run("doctor")
	if code != 1 || !strings.Contains(out, "[fail] 配置") {
		t.Errorf("配置无效时 doctor = %d %s", code, out)
	}
}

func TestUsageErrors(t *testing.T) {
	c := newCLI(t, nil)
	for _, args := range [][]string{{"status", "extra"}, {"logs", "--bogus"}, {"nope"}, {"version", "x"}} {
		if _, _, code := c.run(args...); code != 2 {
			t.Errorf("%v 的退出码 = %d，应为 2", args, code)
		}
	}
	out, _, code := c.run("openapi")
	if code != 0 || !strings.Contains(out, "version: \"1\"") || !strings.HasPrefix(out, "components:") {
		t.Errorf("openapi = %d %.200s", code, out)
	}
	out, _, code = c.run("version")
	if code != 0 || !strings.HasPrefix(out, "sn-workbench ") {
		t.Errorf("version = %d %s", code, out)
	}
}

func TestTailLines(t *testing.T) {
	path := filepath.Join(t.TempDir(), "server.log")
	if _, err := daemon.TailLines(path, 5); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("文件不存在时应报错：%v", err)
	}
	var b strings.Builder
	for i := range 100000 {
		b.WriteString("line " + strconv.Itoa(i) + "\n")
	}
	os.WriteFile(path, []byte(b.String()), 0o600)
	lines, err := daemon.TailLines(path, 3)
	if err != nil || strings.Join(lines, "|") != "line 99997|line 99998|line 99999" {
		t.Errorf("TailLines = %v %v", lines, err)
	}
	os.WriteFile(path, []byte("a\nb"), 0o600)
	if lines, _ := daemon.TailLines(path, 5); strings.Join(lines, "|") != "a|b" {
		t.Errorf("行数不足时 = %v", lines)
	}
	os.WriteFile(path, nil, 0o600)
	if lines, _ := daemon.TailLines(path, 5); len(lines) != 0 {
		t.Errorf("空文件 = %v", lines)
	}
}

type syncBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *syncBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.String()
}

func TestLogsFollow(t *testing.T) {
	dataDir := t.TempDir()
	paths := config.NewPaths(dataDir)
	os.MkdirAll(paths.LogsDir, 0o700)
	os.WriteFile(paths.ServerLog, []byte("old 1\nold 2\n"), 0o600)
	var out, errOut syncBuffer
	env := daemon.Env{DataDir: dataDir, Stdout: &out, Stderr: &errOut, HomeDir: dataDir}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan int, 1)
	go func() { done <- daemon.Logs(ctx, env, 1, true) }()
	waitFor := func(want string) {
		t.Helper()
		deadline := time.Now().Add(5 * time.Second)
		for !strings.Contains(out.String(), want) {
			if time.Now().After(deadline) {
				t.Fatalf("没有输出 %q：%q", want, out.String())
			}
			time.Sleep(20 * time.Millisecond)
		}
	}
	waitFor("old 2\n")
	f, _ := os.OpenFile(paths.ServerLog, os.O_APPEND|os.O_WRONLY, 0o600)
	f.WriteString("new 1\n")
	f.Close()
	waitFor("new 1\n")
	// 轮转：旧文件改名，新文件从头读。
	os.Rename(paths.ServerLog, paths.ServerLog+".1")
	os.WriteFile(paths.ServerLog, []byte("rotated 1\n"), 0o600)
	waitFor("rotated 1\n")
	cancel()
	if code := <-done; code != 0 {
		t.Errorf("Logs 退出码 = %d %s", code, errOut.String())
	}
	if strings.Contains(out.String(), "old 1") {
		t.Errorf("--lines 1 只应输出最后一行旧日志：%q", out.String())
	}
}
