//go:build e2e

// Package e2e 是端到端验收：用 make build 构建的 bin/sn-workbench、临时数据目录和测试注册表（mock、pyexample），
// 从外部驱动服务（子命令、真实的 curl、ACP 客户端），不 import 服务的实现。
//
// 运行：cd apps && go test -tags e2e -count=1 ./e2e/...
// 真实执行器：SNW_E2E_REAL=1 go test -tags e2e -count=1 -run Real ./e2e/...（会产生费用）
//
// 所有用例都只用临时目录：数据目录、HOME、工作区都在 /tmp 下，TCP 用随机端口，不碰真实的 ~/.sn/workbench。
package e2e

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"go.yaml.in/yaml/v3"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/testutil"
)

// waitTimeout 是等待一个状态出现的上限。
const waitTimeout = 60 * time.Second

// binary 返回 make build 构建的 bin/sn-workbench；没有构建时让测试失败。
func binary(t testing.TB) string {
	t.Helper()
	p := filepath.Join(testutil.RepoRoot(t), "bin", "sn-workbench")
	if _, err := os.Stat(p); err != nil {
		t.Fatalf("未构建：%s 不存在，先在仓库根目录运行 make build", p)
	}
	return p
}

type serverOptions struct {
	// tcp 为 true 时在 127.0.0.1 的随机端口上开 TCP。
	tcp bool
	// config 覆盖配置的顶层字段，例如 "limits"、"policy"。
	config map[string]any
	// agents 返回追加到测试注册表里的执行器（可以用 s 的临时目录）。
	agents func(s *server) []map[string]any
	// env 是服务额外的环境变量（KEY=VALUE）。
	env []string
	// realEnv 为 true 时用真实的 HOME 和环境变量（真实执行器要用本机的登录状态），并用内置的注册表；
	// 数据目录和工作区仍然是临时的。
	realEnv bool
}

// server 是一个用临时数据目录、在后台运行的 sn-workbench serve（由 start 拉起）。
type server struct {
	t         *testing.T
	bin       string
	base      string
	dataDir   string
	home      string
	ws        string
	mockState string
	env       []string
	// global 是子命令前的全局参数。
	global []string

	ep    config.Endpoint
	token string

	mu   sync.Mutex
	urls []string
}

func newServer(t *testing.T, o serverOptions) *server {
	t.Helper()
	root := testutil.RepoRoot(t)
	s := &server{t: t, bin: binary(t), base: testutil.ShortTempDir(t)}
	s.dataDir = filepath.Join(s.base, "data")
	s.home = filepath.Join(s.base, "home")
	s.ws = filepath.Join(s.base, "ws")
	s.mockState = filepath.Join(s.base, "mock-state")
	for _, d := range []string{s.home, s.ws, s.mockState} {
		if err := os.MkdirAll(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	tcp := ""
	if o.tcp {
		tcp = "127.0.0.1:0"
	}
	cfg := map[string]any{
		"listen":          map[string]any{"tcp": tcp},
		"workspace_roots": []string{s.ws},
		"root_dir":        root,
	}
	if o.realEnv {
		s.env = withoutWorkbenchEnv(os.Environ())
		s.home, _ = os.UserHomeDir()
	} else {
		testutil.RequireAgents(t)
		var extra []map[string]any
		if o.agents != nil {
			extra = o.agents(s)
		}
		cfg["agents_file"] = s.registry(extra)
		s.env = testutil.Env(s.home, o.env...)
	}
	for k, v := range o.config {
		cfg[k] = v
	}
	testutil.WriteConfig(t, s.dataDir, cfg)
	s.global = []string{"--data-dir", s.dataDir}
	t.Cleanup(func() {
		s.run("stop") // 只停本测试的服务：数据目录是临时的
		if t.Failed() {
			s.logServerTail(60)
		}
	})
	return s
}

// logServerTail 把 server.log 的最后 n 行写进测试日志，方便定位失败原因。
func (s *server) logServerTail(n int) {
	data, err := os.ReadFile(s.paths().ServerLog)
	if err != nil {
		return
	}
	lines := strings.Split(strings.TrimRight(string(data), "\n"), "\n")
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	s.t.Logf("server.log 的最后 %d 行：\n%s", len(lines), strings.Join(lines, "\n"))
}

func withoutWorkbenchEnv(env []string) []string {
	var out []string
	for _, kv := range env {
		if name, _, _ := strings.Cut(kv, "="); !strings.HasPrefix(name, "SN_WORKBENCH_") {
			out = append(out, kv)
		}
	}
	return out
}

// registry 写测试注册表（mock、pyexample），追加 extra，返回路径。
func (s *server) registry(extra []map[string]any) string {
	path := testutil.TestRegistry(s.t, filepath.Join(s.base, "agents"), testutil.RegistryOptions{MockState: s.mockState})
	if len(extra) == 0 {
		return path
	}
	data, err := os.ReadFile(path)
	if err != nil {
		s.t.Fatal(err)
	}
	var reg struct {
		Agents []map[string]any `yaml:"agents"`
	}
	if err := yaml.Unmarshal(data, &reg); err != nil {
		s.t.Fatal(err)
	}
	reg.Agents = append(reg.Agents, extra...)
	if data, err = yaml.Marshal(reg); err != nil {
		s.t.Fatal(err)
	}
	if err := os.WriteFile(path, data, 0o644); err != nil {
		s.t.Fatal(err)
	}
	return path
}

// mockAgent 返回测试注册表里 mock 的条目（复制一份），用来派生别的测试执行器。
func (s *server) mockAgent() map[string]any {
	return map[string]any{
		"id":      "mock",
		"name":    "Mock",
		"command": "node",
		"args":    []string{testutil.MockAgentScript(s.t)},
		"env":     map[string]any{"set": map[string]string{"SNW_MOCK_STATE_DIR": s.mockState}},
		"modes": map[string]any{
			"read-only":       map[string]any{"acp_mode": "plan"},
			"workspace-write": map[string]any{"acp_mode": "acceptEdits"},
			"ask":             map[string]any{"acp_mode": "default"},
			"full-access":     map[string]any{"acp_mode": "default"},
		},
		"isolation": "partial",
	}
}

// run 运行 sn-workbench <全局参数> args，返回 stdout、stderr 和退出码。
func (s *server) run(args ...string) (stdout, stderr string, code int) {
	s.t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, s.bin, append(slices.Clone(s.global), args...)...)
	cmd.Env = s.env
	cmd.Dir = s.base
	var so, se bytes.Buffer
	cmd.Stdout, cmd.Stderr = &so, &se
	err := cmd.Run()
	if err != nil {
		var exitErr *exec.ExitError
		if !errors.As(err, &exitErr) {
			s.t.Fatalf("运行 sn-workbench %v 失败：%v", args, err)
		}
		code = exitErr.ExitCode()
	}
	return so.String(), se.String(), code
}

// start 用 start 子命令在后台启动服务，读出 endpoint.json 和 token。
func (s *server) start() {
	s.t.Helper()
	out, errOut, code := s.run("start")
	if code != 0 {
		s.t.Fatalf("start 以 %d 退出\nstdout: %s\nstderr: %s", code, out, errOut)
	}
	s.loadEndpoint()
}

func (s *server) loadEndpoint() {
	s.t.Helper()
	paths := s.paths()
	ep, err := config.ReadEndpoint(paths.Endpoint)
	if err != nil {
		s.t.Fatalf("读取 endpoint.json 失败：%v", err)
	}
	token, err := os.ReadFile(paths.Token)
	if err != nil {
		s.t.Fatal(err)
	}
	s.ep, s.token = *ep, strings.TrimSpace(string(token))
}

func (s *server) paths() config.Paths { return config.NewPaths(s.dataDir) }

// stop 用 stop 子命令停止服务。
func (s *server) stop() {
	s.t.Helper()
	out, errOut, code := s.run("stop")
	if code != 0 {
		s.t.Fatalf("stop 以 %d 退出\nstdout: %s\nstderr: %s", code, out, errOut)
	}
}

// ---- curl ----

type transport string

const (
	viaUnix transport = "unix"
	viaTCP  transport = "tcp"
)

// request 是一次 curl 请求。
type request struct {
	via     transport
	method  string
	path    string
	body    any // nil 表示没有请求体；[]byte 原样发送，其他值编码成 JSON
	headers []string
	// ctype 是请求体的 Content-Type，默认 application/json。
	ctype string
	// auth 是 TCP 请求的 Authorization 头：""（默认）用服务的 token，"-" 表示不带。
	auth string
	// stream 为 true 时不缓冲输出（SSE）。
	stream bool
}

type response struct {
	status int
	header http.Header
	body   []byte
}

func (r response) String() string { return fmt.Sprintf("%d %s", r.status, r.body) }

var curlSeq struct {
	sync.Mutex
	n int
}

// curl 用真实的 curl 发请求。token 只通过 -H @文件 传给 curl，不出现在命令行和网址里。
func (s *server) curl(r request) response {
	s.t.Helper()
	curlSeq.Lock()
	curlSeq.n++
	n := curlSeq.n
	curlSeq.Unlock()
	dir := filepath.Join(s.base, "curl", strconv.Itoa(n))
	if err := os.MkdirAll(dir, 0o700); err != nil {
		s.t.Fatal(err)
	}
	headerFile, bodyFile := filepath.Join(dir, "headers"), filepath.Join(dir, "body")
	// --noproxy '*'：请求只发往本机，不走环境变量里的代理。
	args := []string{"-sS", "--noproxy", "*", "--max-time", "900", "-X", r.method, "-D", headerFile, "-o", bodyFile, "-w", "%{http_code}"}
	if r.stream {
		args = append(args, "-N")
	}
	var url string
	switch r.via {
	case viaUnix:
		args = append(args, "--unix-socket", s.ep.Unix)
		url = "http://local" + r.path
	case viaTCP:
		if s.ep.TCP == "" {
			s.t.Fatal("服务没有开 TCP")
		}
		url = "http://" + s.ep.TCP + r.path
		switch r.auth {
		case "":
			args = append(args, "-H", "@"+s.headerFile(dir, "Authorization: Bearer "+s.token))
		case "-":
		default:
			args = append(args, "-H", "@"+s.headerFile(dir, "Authorization: "+r.auth))
		}
	}
	for _, h := range r.headers {
		args = append(args, "-H", h)
	}
	if r.body != nil {
		data, ok := r.body.([]byte)
		if !ok {
			var err error
			if data, err = json.Marshal(r.body); err != nil {
				s.t.Fatal(err)
			}
		}
		reqFile := filepath.Join(dir, "request")
		if err := os.WriteFile(reqFile, data, 0o600); err != nil {
			s.t.Fatal(err)
		}
		ctype := r.ctype
		if ctype == "" {
			ctype = "application/json"
		}
		args = append(args, "-H", "Content-Type: "+ctype, "--data-binary", "@"+reqFile)
	}
	args = append(args, url)
	s.recordURL(url)
	cmd := exec.Command("curl", args...)
	cmd.Env = s.env
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		s.t.Fatalf("curl %s %s 失败：%v\n%s", r.method, url, err, stderr.String())
	}
	status, err := strconv.Atoi(strings.TrimSpace(string(out)))
	if err != nil {
		s.t.Fatalf("curl 输出的状态码无法解析：%q", out)
	}
	body, _ := os.ReadFile(bodyFile)
	headers, _ := os.ReadFile(headerFile)
	return response{status: status, header: parseHeaders(headers), body: body}
}

// headerFile 把一行请求头写进只有自己能读的文件，供 curl -H @文件 使用。
func (s *server) headerFile(dir, line string) string {
	p := filepath.Join(dir, "auth-header")
	if err := os.WriteFile(p, []byte(line+"\n"), 0o600); err != nil {
		s.t.Fatal(err)
	}
	return p
}

func (s *server) recordURL(u string) {
	s.mu.Lock()
	s.urls = append(s.urls, u)
	s.mu.Unlock()
}

func (s *server) recordedURLs() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return slices.Clone(s.urls)
}

// parseHeaders 解析 curl -D 写出的响应头（有多段时取最后一段）。
func parseHeaders(data []byte) http.Header {
	h := http.Header{}
	blocks := strings.Split(strings.ReplaceAll(string(data), "\r\n", "\n"), "\n\n")
	last := ""
	for _, b := range blocks {
		if strings.TrimSpace(b) != "" {
			last = b
		}
	}
	for i, line := range strings.Split(last, "\n") {
		if i == 0 {
			continue // 状态行
		}
		if name, value, ok := strings.Cut(line, ":"); ok {
			h.Add(strings.TrimSpace(name), strings.TrimSpace(value))
		}
	}
	return h
}

// call 发请求，要求状态码为 want，把响应体解码到 out（可为 nil）。
func (s *server) call(r request, want int, out any) response {
	s.t.Helper()
	res := s.curl(r)
	if res.status != want {
		s.t.Fatalf("%s %s %s：状态码 %d，期望 %d：%s", r.via, r.method, r.path, res.status, want, res.body)
	}
	if out != nil {
		if err := json.Unmarshal(res.body, out); err != nil {
			s.t.Fatalf("%s %s 的响应无法解析：%v\n%s", r.method, r.path, err, res.body)
		}
	}
	return res
}

// problem 发请求，要求返回 problem+json，状态码和错误码符合期望。
func (s *server) problem(r request, status int, code string) apitypes.Problem {
	s.t.Helper()
	res := s.curl(r)
	var p apitypes.Problem
	json.Unmarshal(res.body, &p)
	if res.status != status || p.Code != code || !strings.HasPrefix(res.header.Get("Content-Type"), apitypes.ProblemContentType) {
		s.t.Errorf("%s %s %s：期望 %d %s，得到 %d %s（%s）", r.via, r.method, r.path, status, code, res.status, res.body, res.header.Get("Content-Type"))
	}
	return p
}

// sessionBody 是新建会话的请求体。
func (s *server) sessionBody(agent, mode, prompt string, extra ...any) map[string]any {
	b := map[string]any{"agent": agent, "workspace": s.ws}
	if mode != "" {
		b["mode"] = mode
	}
	if prompt != "" {
		b["prompt"] = prompt
	}
	for i := 0; i+1 < len(extra); i += 2 {
		b[extra[i].(string)] = extra[i+1]
	}
	return b
}

// turn 读取轮次。
func (s *server) turn(via transport, sid, tid string) apitypes.Turn {
	s.t.Helper()
	var turn apitypes.Turn
	s.call(request{via: via, method: "GET", path: "/api/sessions/" + sid + "/turns/" + tid}, http.StatusOK, &turn)
	return turn
}

// detail 读取会话详情。
func (s *server) detail(via transport, sid string) apitypes.SessionDetail {
	s.t.Helper()
	var d apitypes.SessionDetail
	s.call(request{via: via, method: "GET", path: "/api/sessions/" + sid}, http.StatusOK, &d)
	return d
}

// waitTurn 轮询直到轮次满足 ok。
func (s *server) waitTurn(via transport, sid, tid, what string, ok func(apitypes.Turn) bool) apitypes.Turn {
	s.t.Helper()
	deadline := time.Now().Add(waitTimeout)
	for {
		turn := s.turn(via, sid, tid)
		if ok(turn) {
			return turn
		}
		if time.Now().After(deadline) {
			s.t.Fatalf("等轮次 %s %s 超时，当前：%+v", tid, what, turn)
		}
		time.Sleep(100 * time.Millisecond)
	}
}

func (s *server) waitFinished(via transport, sid, tid string) apitypes.Turn {
	s.t.Helper()
	return s.waitTurn(via, sid, tid, "结束", func(t apitypes.Turn) bool {
		switch t.Status {
		case apitypes.TurnSucceeded, apitypes.TurnFailed, apitypes.TurnCanceled, apitypes.TurnInterrupted:
			return true
		}
		return false
	})
}

func (s *server) waitStatus(via transport, sid, tid, status string) apitypes.Turn {
	s.t.Helper()
	return s.waitTurn(via, sid, tid, "变为 "+status, func(t apitypes.Turn) bool { return t.Status == status })
}

// events 读取会话的全部事件（JSON 分页）。
func (s *server) events(via transport, sid string) []apitypes.Event {
	s.t.Helper()
	var all []apitypes.Event
	after := int64(0)
	for {
		var page apitypes.EventPage
		s.call(request{via: via, method: "GET", path: fmt.Sprintf("/api/sessions/%s/events?after=%d&limit=1000", sid, after)}, http.StatusOK, &page)
		all = append(all, page.Events...)
		if len(page.Events) == 0 {
			return all
		}
		after = page.NextAfter
	}
}

// ---- SSE ----

type sseEvent struct {
	id    string
	event string
	data  string
}

// parseSSE 解析 SSE 文本。
func parseSSE(text string) []sseEvent {
	var out []sseEvent
	var cur sseEvent
	var data []string
	for line := range strings.SplitSeq(strings.ReplaceAll(text, "\r\n", "\n"), "\n") {
		switch {
		case line == "":
			if cur.event != "" || len(data) > 0 || cur.id != "" {
				cur.data = strings.Join(data, "\n")
				out = append(out, cur)
			}
			cur, data = sseEvent{}, nil
		case strings.HasPrefix(line, ":"):
		case strings.HasPrefix(line, "id:"):
			cur.id = strings.TrimSpace(strings.TrimPrefix(line, "id:"))
		case strings.HasPrefix(line, "event:"):
			cur.event = strings.TrimSpace(strings.TrimPrefix(line, "event:"))
		case strings.HasPrefix(line, "data:"):
			data = append(data, strings.TrimPrefix(strings.TrimPrefix(line, "data:"), " "))
		}
	}
	return out
}

// ---- 进程和文件 ----

// alive 报告进程是否存在。
func alive(pid int) bool {
	err := syscall.Kill(pid, 0)
	return err == nil || errors.Is(err, syscall.EPERM)
}

// groupAlive 报告进程组是否还有进程。
func groupAlive(pgid int) bool {
	err := syscall.Kill(-pgid, 0)
	return err == nil || errors.Is(err, syscall.EPERM)
}

// gitStatus 返回仓库的 git status --short。
func gitStatus(t *testing.T) string {
	t.Helper()
	cmd := exec.Command("git", "status", "--short")
	cmd.Dir = testutil.RepoRoot(t)
	out, err := cmd.Output()
	if err != nil {
		t.Fatalf("git status 失败：%v", err)
	}
	return string(out)
}

// mockCall 是 mock 记录的一次客户端调用（<SNW_MOCK_STATE_DIR>/calls.jsonl）。
type mockCall struct {
	PID    int             `json:"pid"`
	Method string          `json:"method"`
	Params json.RawMessage `json:"params"`
	Result json.RawMessage `json:"result"`
}

func (s *server) mockCalls(method string) []mockCall {
	s.t.Helper()
	data, err := os.ReadFile(filepath.Join(s.mockState, "calls.jsonl"))
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		s.t.Fatal(err)
	}
	var out []mockCall
	for line := range strings.SplitSeq(string(data), "\n") {
		var c mockCall
		if json.Unmarshal([]byte(line), &c) == nil && c.Method == method {
			out = append(out, c)
		}
	}
	return out
}

// mockPID 返回创建了 ACP 会话 acpID 的 mock 进程。
func (s *server) mockPID(acpID string) int {
	s.t.Helper()
	for _, c := range s.mockCalls("session/new") {
		var r struct {
			SessionID string `json:"sessionId"`
		}
		json.Unmarshal(c.Result, &r)
		if r.SessionID == acpID {
			return c.PID
		}
	}
	s.t.Fatalf("mock 没有记录 ACP 会话 %s 的 session/new", acpID)
	return 0
}

func deref(p *string) string {
	if p == nil {
		return ""
	}
	return *p
}

// optionOfKind 返回审批里 kind 对应的选项。
func optionOfKind(t *testing.T, p apitypes.Permission, kind string) string {
	t.Helper()
	for _, o := range p.Options {
		if o.Kind == kind {
			return o.OptionID
		}
	}
	t.Fatalf("审批没有 %s 选项：%+v", kind, p.Options)
	return ""
}
