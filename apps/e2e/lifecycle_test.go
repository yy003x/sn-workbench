//go:build e2e

package e2e

import (
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/daemon"
	"sn-workbench/apps/internal/testutil"
)

// 生命周期：start、status、stop；数据目录 0700、socket 和 token 0600；TCP 只监听 127.0.0.1；
// stop 删除 socket、server.pid 和 endpoint.json；运行前后 git status --short 一致。
func TestLifecycle(t *testing.T) {
	t.Parallel()
	before := gitStatus(t)
	s := newServer(t, serverOptions{tcp: true})
	out, errOut, code := s.run("start")
	if code != 0 || !strings.Contains(out, "已启动") {
		t.Fatalf("start = %d\nstdout: %s\nstderr: %s", code, out, errOut)
	}
	s.loadEndpoint()
	paths := s.paths()
	pid := s.ep.PID

	out, _, code = s.run("status")
	if code != 0 || !strings.Contains(out, "运行中") || !strings.Contains(out, strconv.Itoa(pid)) {
		t.Errorf("status = %d %s", code, out)
	}
	out, _, code = s.run("status", "--json")
	var info daemon.StatusInfo
	if err := json.Unmarshal([]byte(out), &info); err != nil || code != 0 || !info.Running || info.PID != pid || info.TCP != s.ep.TCP || info.Unix != s.ep.Unix {
		t.Errorf("status --json = %d %s", code, out)
	}
	out, _, code = s.run("start")
	if code != 0 || !strings.Contains(out, "已在运行") {
		t.Errorf("再次 start = %d %s", code, out)
	}

	// 权限。
	for path, want := range map[string]os.FileMode{s.dataDir: 0o700, s.ep.Unix: 0o600, paths.Token: 0o600, paths.Endpoint: 0o600, paths.PID: 0o600, paths.DB: 0o600} {
		fi, err := os.Stat(path)
		if err != nil || fi.Mode().Perm() != want {
			t.Errorf("%s 的权限应为 %#o：%v %v", path, want, fi.Mode().Perm(), err)
		}
	}
	if fi, err := os.Stat(s.ep.Unix); err != nil || fi.Mode()&os.ModeSocket == 0 {
		t.Errorf("%s 不是 socket：%v", s.ep.Unix, err)
	}
	if len(s.token) != 64 {
		t.Errorf("token 应是 32 字节的十六进制，长度为 %d", len(s.token))
	}

	// TCP 只监听 127.0.0.1（随机端口，不是 8790）。
	host, port, err := net.SplitHostPort(s.ep.TCP)
	if err != nil || host != "127.0.0.1" || port == "8790" || port == "0" {
		t.Errorf("TCP 地址 = %q", s.ep.TCP)
	}
	checkListenAddrs(t, pid, port)

	// 两种方式都能访问。
	var h apitypes.Health
	s.call(request{via: viaUnix, method: "GET", path: "/api/health"}, http.StatusOK, &h)
	if !h.OK {
		t.Errorf("health = %+v", h)
	}
	var list apitypes.SessionList
	s.call(request{via: viaTCP, method: "GET", path: "/api/sessions"}, http.StatusOK, &list)

	out, errOut, code = s.run("stop")
	if code != 0 || !strings.Contains(out, "已停止") {
		t.Fatalf("stop = %d %s %s", code, out, errOut)
	}
	for _, p := range []string{s.ep.Unix, paths.PID, paths.Endpoint} {
		if _, err := os.Lstat(p); !errors.Is(err, os.ErrNotExist) {
			t.Errorf("stop 之后 %s 应已删除：%v", p, err)
		}
	}
	if alive(pid) {
		t.Errorf("stop 之后进程 %d 仍然存在", pid)
	}
	out, _, code = s.run("status")
	if code != 3 || !strings.Contains(out, "未运行") {
		t.Errorf("stop 之后 status = %d %s", code, out)
	}
	if after := gitStatus(t); after != before {
		t.Errorf("运行前后 git status --short 不一致\n之前：\n%s\n之后：\n%s", before, after)
	}
}

// checkListenAddrs 确认服务只在 127.0.0.1:port 上监听 TCP：用 lsof 列出监听的地址（macOS 自带；
// Linux 上没有 lsof 时只做第二步），再从本机的其他地址（[::1] 和各网卡的地址）请求 /api/health，
// 不能得到服务的回答。只看是不是服务在回答，而不是能不能建立连接：TUN 模式的代理会替任何地址接受连接。
func checkListenAddrs(t *testing.T, pid int, port string) {
	t.Helper()
	if lsof, err := exec.LookPath("lsof"); err == nil {
		out, err := exec.Command(lsof, "-nP", "-a", "-p", strconv.Itoa(pid), "-iTCP", "-sTCP:LISTEN", "-Fn").Output()
		if err != nil {
			t.Errorf("lsof 失败：%v", err)
		}
		var addrs []string
		for line := range strings.SplitSeq(string(out), "\n") {
			if addr, ok := strings.CutPrefix(line, "n"); ok {
				addrs = append(addrs, addr)
			}
		}
		if !slices.Equal(addrs, []string{"127.0.0.1:" + port}) {
			t.Errorf("监听的 TCP 地址 = %v，应只有 127.0.0.1:%s", addrs, port)
		}
	} else {
		t.Log("没有 lsof，只用请求测试检查监听地址")
	}
	targets := []string{net.JoinHostPort("::1", port)}
	if ifaces, err := net.InterfaceAddrs(); err == nil {
		for _, a := range ifaces {
			if ipn, ok := a.(*net.IPNet); ok && !ipn.IP.IsLoopback() && !ipn.IP.IsLinkLocalUnicast() {
				targets = append(targets, net.JoinHostPort(ipn.IP.String(), port))
			}
		}
	}
	client := &http.Client{Timeout: time.Second, Transport: &http.Transport{Proxy: nil}} // 不走环境变量里的代理
	for _, addr := range targets {
		req, _ := http.NewRequest(http.MethodGet, "http://"+addr+"/api/health", nil)
		req.Host = "127.0.0.1:" + port // 服务的 Host 校验只放行 loopback
		resp, err := client.Do(req)
		if err != nil {
			continue
		}
		var h apitypes.Health
		err = json.NewDecoder(resp.Body).Decode(&h)
		resp.Body.Close()
		if err == nil && h.OK && h.Version != "" {
			t.Errorf("从 %s 能访问服务：TCP 应只监听 127.0.0.1", addr)
		}
	}
}

// 只碰 ~/.sn/workbench：HOME 是空的临时目录，不指定 --data-dir 启动服务并完成一轮任务，
// 之后 $HOME/.sn 下只有 workbench/。配置文件用 --config 从 HOME 之外指定（测试注册表、随机端口）。
func TestHomeIsolation(t *testing.T) {
	t.Parallel()
	testutil.RequireAgents(t)
	bin := binary(t)
	base := testutil.ShortTempDir(t)
	home, ws := filepath.Join(base, "home"), filepath.Join(base, "ws")
	for _, d := range []string{home, ws} {
		if err := os.MkdirAll(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	cfg := testutil.BaseConfig(t, true, ws)
	cfgFile := filepath.Join(base, "config.yaml")
	data, _ := json.Marshal(cfg) // JSON 也是合法的 YAML
	if err := os.WriteFile(cfgFile, data, 0o600); err != nil {
		t.Fatal(err)
	}
	s := &server{t: t, bin: bin, base: base, home: home, ws: ws, env: testutil.Env(home), global: []string{"--config", cfgFile}}
	s.dataDir = filepath.Join(home, ".sn", "workbench")
	t.Cleanup(func() { s.run("stop") })
	s.start()
	if s.ep.Unix != filepath.Join(s.dataDir, "workbench.sock") {
		t.Errorf("socket = %s，应在 $HOME/.sn/workbench 下", s.ep.Unix)
	}
	var res apitypes.TurnResult
	s.call(request{via: viaUnix, method: "POST", path: "/api/sessions?wait=1", body: s.sessionBody("mock", "", "hello home")}, http.StatusOK, &res)
	if res.Turn.Status != apitypes.TurnSucceeded || deref(res.Turn.ResultText) != "hello home" {
		t.Errorf("轮次 = %+v", res.Turn)
	}
	s.stop()

	entries, err := os.ReadDir(filepath.Join(home, ".sn"))
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, e := range entries {
		names = append(names, e.Name())
	}
	if !slices.Equal(names, []string{"workbench"}) {
		t.Errorf("$HOME/.sn 下应只有 workbench：%v", names)
	}
	if fi, err := os.Stat(s.dataDir); err != nil || fi.Mode().Perm() != 0o700 {
		t.Errorf("数据目录的权限应为 0700：%v", err)
	}
	if others, _ := os.ReadDir(home); len(others) != 1 {
		t.Logf("HOME 下的条目：%v", others)
	}
}
