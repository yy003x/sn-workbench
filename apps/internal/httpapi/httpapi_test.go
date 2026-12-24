package httpapi

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/danielgtaylor/huma/v2"
	"github.com/danielgtaylor/huma/v2/adapters/humago"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/events"
	"sn-workbench/apps/internal/store"
	"sn-workbench/apps/internal/workspace"
)

const testToken = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

type testEnv struct {
	srv  *Server
	tcp  *httptest.Server // TransportTCP 的处理链
	unix *httptest.Server // TransportUnix 的处理链（测试里同样走 loopback，只为区分认证规则）
	db   *store.DB
	bus  *events.Bus
	root string
	now  time.Time
	mu   sync.Mutex
}

func (e *testEnv) setNow(t time.Time) {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.now = t
}

func newTestEnv(t *testing.T) *testEnv {
	t.Helper()
	ctx := context.Background()
	root, _ := filepath.EvalSymlinks(t.TempDir())
	for _, d := range []string{"proj/.git", "proj/src", ".hidden", "plain"} {
		os.MkdirAll(filepath.Join(root, d), 0o755)
	}
	dataDir := t.TempDir()
	cfg, err := config.Defaults()
	if err != nil {
		t.Fatal(err)
	}
	cfg.DataDir, cfg.SocketPath, cfg.RootDir, cfg.WorkspaceRoots = dataDir, filepath.Join(dataDir, "workbench.sock"), "/repo", []string{root}
	cfg.Limits.RequestMaxBytes = 1024
	db, err := store.Open(ctx, filepath.Join(dataDir, "workbench.db"))
	if err != nil {
		t.Fatal(err)
	}
	bus := events.NewBus(db, events.Options{FlushInterval: 5 * time.Millisecond})
	roots, err := workspace.NewRoots([]string{root}, "")
	if err != nil {
		t.Fatal(err)
	}
	e := &testEnv{db: db, bus: bus, root: root, now: time.Now()}
	var tcpAddr string
	e.srv = New(Deps{
		Config: cfg, Version: "test", StartedAt: e.now.Add(-5 * time.Second), Token: testToken,
		Store: db, Bus: bus, Roots: roots, PingInterval: 40 * time.Millisecond,
		TCPAddr: func() string { return tcpAddr },
		Now: func() time.Time {
			e.mu.Lock()
			defer e.mu.Unlock()
			return e.now
		},
	})
	registerTestOps(e.srv)
	e.tcp = httptest.NewServer(e.srv.Handler(TransportTCP))
	tcpAddr = e.tcp.Listener.Addr().String()
	e.unix = httptest.NewServer(e.srv.Handler(TransportUnix))
	t.Cleanup(func() {
		e.tcp.Close()
		e.unix.Close()
		bus.Close(context.Background())
		db.Close()
	})
	return e
}

type echoBody struct {
	Name string `json:"name"`
	Mode string `json:"mode,omitempty" enum:"read-only,ask"`
}

// registerTestOps 注册只在测试里存在的操作：带 JSON 请求体的写接口、panic、普通错误和 SSE。
func registerTestOps(s *Server) {
	register(s, huma.Operation{OperationID: "testEcho", Method: http.MethodPost, Path: "/api/test/echo"},
		func(_ context.Context, in *struct{ Body echoBody }) (*struct{ Body echoBody }, error) {
			return &struct{ Body echoBody }{Body: in.Body}, nil
		})
	register(s, huma.Operation{OperationID: "testNoop", Method: http.MethodPost, Path: "/api/test/noop", DefaultStatus: http.StatusNoContent},
		func(context.Context, *struct{}) (*struct{}, error) { return nil, nil })
	register(s, huma.Operation{OperationID: "testPanic", Method: http.MethodGet, Path: "/api/test/panic"},
		func(context.Context, *struct{}) (*struct{}, error) { panic("boom") })
	register(s, huma.Operation{OperationID: "testFail", Method: http.MethodGet, Path: "/api/test/fail"},
		func(context.Context, *struct{}) (*struct{}, error) {
			return nil, errors.New("sqlite: /secret/path/workbench.db is locked")
		})
	type eventsInput struct {
		Turn        string `query:"turn"`
		After       string `query:"after"`
		LastEventID string `header:"Last-Event-ID"`
	}
	register(s, huma.Operation{
		OperationID: "testEvents", Method: http.MethodGet, Path: "/api/test/events",
		Responses: map[string]*huma.Response{"200": {Description: "SSE", Content: map[string]*huma.MediaType{"text/event-stream": EventStreamContent()}}},
	}, func(_ context.Context, in *eventsInput) (*huma.StreamResponse, error) {
		after, err := ResumeAfter(in.LastEventID, in.After)
		if err != nil {
			return nil, err
		}
		return &huma.StreamResponse{Body: func(hctx huma.Context) {
			r, w := humago.Unwrap(hctx)
			s.ServeEventStream(r.Context(), w, EventStream{
				Filter: events.Filter{SessionID: "ses_1", TurnID: in.Turn},
				After:  after,
				Until:  func(ev events.Event) bool { return ev.Type == events.TurnFinished },
				Prelude: func(sw *SSEWriter) error {
					return sw.SendJSON("", events.StreamSession, map[string]string{"id": "ses_1"})
				},
				Epilogue: func(sw *SSEWriter) error {
					return sw.SendJSON("", events.StreamEnd, map[string]string{"turn": in.Turn})
				},
			})
		}}, nil
	})
}

type reqOpt func(*http.Request)

func header(k, v string) reqOpt { return func(r *http.Request) { r.Header.Set(k, v) } }
func host(h string) reqOpt      { return func(r *http.Request) { r.Host = h } }

func bearer() reqOpt { return header("Authorization", "Bearer "+testToken) }

func do(t *testing.T, srv *httptest.Server, method, path string, body io.Reader, opts ...reqOpt) (*http.Response, []byte) {
	t.Helper()
	req, err := http.NewRequest(method, srv.URL+path, body)
	if err != nil {
		t.Fatal(err)
	}
	for _, o := range opts {
		o(req)
	}
	client := &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(resp.Body)
	return resp, data
}

func expectProblem(t *testing.T, resp *http.Response, body []byte, status int, code string) apitypes.Problem {
	t.Helper()
	if resp.StatusCode != status {
		t.Fatalf("状态码 = %d，应为 %d；body=%s", resp.StatusCode, status, body)
	}
	if ct := resp.Header.Get("Content-Type"); ct != apitypes.ProblemContentType {
		t.Errorf("Content-Type = %q，应为 problem+json；body=%s", ct, body)
	}
	var p apitypes.Problem
	if err := json.Unmarshal(body, &p); err != nil {
		t.Fatalf("问题详情无法解析：%v；body=%s", err, body)
	}
	if p.Code != code || p.Status != status || p.Type == "" || p.Title == "" {
		t.Errorf("问题详情 = %+v，错误码应为 %s", p, code)
	}
	return p
}

func TestHealthIsPublic(t *testing.T) {
	e := newTestEnv(t)
	resp, body := do(t, e.tcp, http.MethodGet, "/api/health", nil)
	var h apitypes.Health
	json.Unmarshal(body, &h)
	if resp.StatusCode != 200 || !h.OK || h.Version != "test" || h.UptimeS != 5 {
		t.Errorf("health = %d %s", resp.StatusCode, body)
	}
}

func TestTCPAuthentication(t *testing.T) {
	e := newTestEnv(t)
	resp, body := do(t, e.tcp, http.MethodGet, "/api/config", nil)
	expectProblem(t, resp, body, 401, apitypes.CodeUnauthorized)
	if resp.Header.Get("WWW-Authenticate") == "" {
		t.Error("401 应带 WWW-Authenticate")
	}
	for _, opt := range []reqOpt{
		header("Authorization", "Bearer wrong"),
		header("Authorization", "Basic "+testToken),
		header("Authorization", "Bearer "+testToken[:63]),
		header("Cookie", SessionCookieName+"=deadbeef"),
		header("Cookie", SessionCookieName+"="+testToken), // cookie 的值是 HMAC，不是 token 本身
	} {
		resp, body := do(t, e.tcp, http.MethodGet, "/api/config", nil, opt)
		expectProblem(t, resp, body, 401, apitypes.CodeUnauthorized)
	}
	for _, opt := range []reqOpt{
		bearer(),
		header("Authorization", "bearer "+testToken),
		header("Cookie", SessionCookieName+"="+SessionCookieValue(testToken)),
	} {
		if resp, body := do(t, e.tcp, http.MethodGet, "/api/config", nil, opt); resp.StatusCode != 200 {
			t.Errorf("有效认证应通过：%d %s", resp.StatusCode, body)
		}
	}
	// 路径清理后才判断，不能用 .. 或重复的 / 绕过。
	for _, p := range []string{"/x/../api/config", "//api/config", "/api/./config"} {
		req, _ := http.NewRequest(http.MethodGet, e.tcp.URL+"/", nil)
		req.URL.Path = p
		resp, err := http.DefaultTransport.RoundTrip(req)
		if err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		if resp.StatusCode != 401 {
			t.Errorf("%s 应要求认证，得到 %d", p, resp.StatusCode)
		}
	}
	// Unix socket 不需要认证。
	resp, body = do(t, e.unix, http.MethodGet, "/api/config", nil)
	if resp.StatusCode != 200 {
		t.Fatalf("unix 访问 /api/config = %d %s", resp.StatusCode, body)
	}
	var cfg apitypes.Config
	json.Unmarshal(body, &cfg)
	if cfg.Listen.TCP != e.tcp.Listener.Addr().String() || cfg.RootDir != "/repo" || len(cfg.WorkspaceRoots) != 1 ||
		cfg.Limits.IdleTimeout != "15m" || cfg.Limits.RequestMaxBytes != 1024 || len(cfg.AgentEnv.Allow) == 0 {
		t.Errorf("config = %s", body)
	}
	if strings.Contains(string(body), testToken) {
		t.Error("配置里不能出现 token")
	}
}

func TestAuthCodeFlow(t *testing.T) {
	e := newTestEnv(t)
	// /api/auth/code 不接受 cookie。
	resp, body := do(t, e.tcp, http.MethodPost, "/api/auth/code", nil, header("Cookie", SessionCookieName+"="+SessionCookieValue(testToken)))
	expectProblem(t, resp, body, 401, apitypes.CodeUnauthorized)

	resp, body = do(t, e.tcp, http.MethodPost, "/api/auth/code", nil, bearer())
	if resp.StatusCode != 200 {
		t.Fatalf("Bearer 获取登录码 = %d %s", resp.StatusCode, body)
	}
	resp, body = do(t, e.unix, http.MethodPost, "/api/auth/code", nil)
	if resp.StatusCode != 200 {
		t.Fatalf("unix 获取登录码 = %d %s", resp.StatusCode, body)
	}
	var code apitypes.AuthCode
	json.Unmarshal(body, &code)
	wantPrefix := "http://" + e.tcp.Listener.Addr().String() + "/auth?code="
	if !strings.HasPrefix(code.URL, wantPrefix) || code.Code == "" || !strings.HasSuffix(code.URL, code.Code) {
		t.Fatalf("登录码 = %+v", code)
	}
	if exp, err := time.Parse(time.RFC3339, code.ExpiresAt); err != nil || exp.Sub(e.now) > AuthCodeTTL+time.Second {
		t.Errorf("expires_at = %q", code.ExpiresAt)
	}

	resp, body = do(t, e.tcp, http.MethodGet, "/auth?code="+code.Code, nil)
	if resp.StatusCode != http.StatusFound || resp.Header.Get("Location") != "/" {
		t.Fatalf("登录 = %d %s", resp.StatusCode, body)
	}
	var cookie *http.Cookie
	for _, c := range resp.Cookies() {
		if c.Name == SessionCookieName {
			cookie = c
		}
	}
	if cookie == nil || cookie.Value != SessionCookieValue(testToken) || !cookie.HttpOnly || cookie.SameSite != http.SameSiteStrictMode ||
		cookie.Path != "/" || cookie.MaxAge != 2592000 {
		t.Fatalf("cookie = %+v", cookie)
	}
	if resp.Header.Get("Cache-Control") != "no-store" || resp.Header.Get("Referrer-Policy") != "no-referrer" {
		t.Error("登录响应应禁止缓存和 Referer")
	}
	// 用 cookie 访问需要认证的接口。
	if resp, _ := do(t, e.tcp, http.MethodGet, "/api/config", nil, header("Cookie", cookie.Name+"="+cookie.Value)); resp.StatusCode != 200 {
		t.Errorf("cookie 认证失败：%d", resp.StatusCode)
	}
	// 登录码只能用一次。
	resp, body = do(t, e.tcp, http.MethodGet, "/auth?code="+code.Code, nil)
	if resp.StatusCode != 401 || !strings.Contains(string(body), "登录链接无效或已过期") || !strings.HasPrefix(resp.Header.Get("Content-Type"), "text/html") {
		t.Errorf("重复使用登录码 = %d %s", resp.StatusCode, body)
	}
	// 过期的登录码无效。
	_, body = do(t, e.unix, http.MethodPost, "/api/auth/code", nil)
	json.Unmarshal(body, &code)
	e.setNow(e.now.Add(AuthCodeTTL + time.Second))
	if resp, _ := do(t, e.tcp, http.MethodGet, "/auth?code="+code.Code, nil); resp.StatusCode != 401 {
		t.Errorf("过期的登录码 = %d", resp.StatusCode)
	}
	if resp, _ := do(t, e.tcp, http.MethodGet, "/auth", nil); resp.StatusCode != 401 {
		t.Errorf("没有登录码 = %d", resp.StatusCode)
	}
}

func TestAuthCodeWithoutTCP(t *testing.T) {
	s := New(Deps{Token: testToken})
	srv := httptest.NewServer(s.Handler(TransportUnix))
	defer srv.Close()
	resp, body := do(t, srv, http.MethodPost, "/api/auth/code", nil)
	expectProblem(t, resp, body, 409, apitypes.CodeTCPDisabled)
}

func TestAuthCodesAreBounded(t *testing.T) {
	now := time.Now()
	a := newAuthCodes(func() time.Time { return now })
	first, _ := a.issue()
	for range maxAuthCodes {
		a.issue()
	}
	if len(a.codes) != maxAuthCodes || a.redeem(first) {
		t.Errorf("登录码数量应有上限，最早的被丢弃：%d", len(a.codes))
	}
}

func TestHostMatchesBoundLoopback(t *testing.T) {
	local := &net.TCPAddr{IP: net.ParseIP("127.1.2.3"), Port: 45678}
	ctx := context.WithValue(t.Context(), http.LocalAddrContextKey, local)
	r := httptest.NewRequestWithContext(ctx, "GET", "http://127.1.2.3:45678/api/health", nil)
	if !hostAllowed(r) {
		t.Fatal("应接受实际监听的回环地址")
	}
	for _, host := range []string{"127.1.2.4:45678", "127.1.2.3:45679", "example.com:45678"} {
		r.Host = host
		if hostAllowed(r) {
			t.Errorf("不应允许 %s", host)
		}
	}
}

func TestHostCheck(t *testing.T) {
	e := newTestEnv(t)
	port := e.tcp.Listener.Addr().String()[strings.LastIndex(e.tcp.Listener.Addr().String(), ":")+1:]
	for _, h := range []string{"evil.example:" + port, "127.0.0.1:1", "127.0.0.1", "localhost.evil.example:" + port, "0.0.0.0:" + port} {
		resp, body := do(t, e.tcp, http.MethodGet, "/api/health", nil, host(h))
		expectProblem(t, resp, body, 403, apitypes.CodeForbiddenHost)
	}
	for _, h := range []string{"127.0.0.1:" + port, "localhost:" + port, "LocalHost:" + port, "[::1]:" + port} {
		if resp, body := do(t, e.tcp, http.MethodGet, "/api/health", nil, host(h)); resp.StatusCode != 200 {
			t.Errorf("Host %s 应允许：%d %s", h, resp.StatusCode, body)
		}
	}
	// Unix socket 不校验 Host。
	if resp, _ := do(t, e.unix, http.MethodGet, "/api/health", nil, host("local")); resp.StatusCode != 200 {
		t.Errorf("unix 不应校验 Host：%d", resp.StatusCode)
	}
}

func TestWriteGuards(t *testing.T) {
	e := newTestEnv(t)
	sameOrigin := "http://" + e.tcp.Listener.Addr().String()
	ctJSON := header("Content-Type", "application/json")
	for _, origin := range []string{"http://evil.example", "null", sameOrigin + "/path", "https://" + e.tcp.Listener.Addr().String()} {
		resp, body := do(t, e.tcp, http.MethodPost, "/api/test/echo", strings.NewReader(`{"name":"a"}`), bearer(), ctJSON, header("Origin", origin))
		expectProblem(t, resp, body, 403, apitypes.CodeForbiddenOrigin)
	}
	resp, body := do(t, e.tcp, http.MethodPost, "/api/test/echo", strings.NewReader(`{"name":"a"}`), bearer(), ctJSON, header("Origin", sameOrigin))
	if resp.StatusCode != 200 || !strings.Contains(string(body), `"name":"a"`) {
		t.Errorf("同源写请求 = %d %s", resp.StatusCode, body)
	}
	// Unix socket 同样校验 Origin。
	resp, body = do(t, e.unix, http.MethodDelete, "/api/test/noop", nil, header("Origin", "http://evil.example"))
	expectProblem(t, resp, body, 403, apitypes.CodeForbiddenOrigin)

	for _, ct := range []string{"text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", "", "application/jsonx"} {
		opts := []reqOpt{bearer()}
		if ct != "" {
			opts = append(opts, header("Content-Type", ct))
		}
		resp, body := do(t, e.tcp, http.MethodPost, "/api/test/echo", strings.NewReader(`{"name":"a"}`), opts...)
		expectProblem(t, resp, body, 415, apitypes.CodeUnsupportedMediaType)
	}
	if resp, body := do(t, e.tcp, http.MethodPost, "/api/test/echo", strings.NewReader(`{"name":"b"}`), bearer(), header("Content-Type", "application/json; charset=utf-8")); resp.StatusCode != 200 {
		t.Errorf("带 charset 的 JSON 应允许：%d %s", resp.StatusCode, body)
	}
	// 没有请求体的写请求不要求 Content-Type。
	if resp, body := do(t, e.unix, http.MethodPost, "/api/test/noop", nil); resp.StatusCode != 204 {
		t.Errorf("没有请求体的 POST = %d %s", resp.StatusCode, body)
	}
	// GET 不校验 Origin。
	if resp, _ := do(t, e.unix, http.MethodGet, "/api/health", nil, header("Origin", "http://evil.example")); resp.StatusCode != 200 {
		t.Errorf("GET 不应校验 Origin：%d", resp.StatusCode)
	}
}

func TestBodyLimit(t *testing.T) {
	e := newTestEnv(t)
	big := `{"name":"` + strings.Repeat("x", 2000) + `"}`
	resp, body := do(t, e.unix, http.MethodPost, "/api/test/echo", strings.NewReader(big), header("Content-Type", "application/json"))
	expectProblem(t, resp, body, 413, apitypes.CodePayloadTooLarge)
	// 不带 Content-Length（分块传输）时，读到超限为止。
	resp, body = do(t, e.unix, http.MethodPost, "/api/test/echo", io.MultiReader(strings.NewReader(big)), header("Content-Type", "application/json"))
	expectProblem(t, resp, body, 413, apitypes.CodePayloadTooLarge)
	if resp, body := do(t, e.unix, http.MethodPost, "/api/test/echo", strings.NewReader(`{"name":"ok"}`), header("Content-Type", "application/json")); resp.StatusCode != 200 {
		t.Errorf("限制以内的请求 = %d %s", resp.StatusCode, body)
	}
}

func TestValidationErrors(t *testing.T) {
	e := newTestEnv(t)
	resp, body := do(t, e.unix, http.MethodPost, "/api/test/echo", strings.NewReader(`{"name":"a","extra":1}`), header("Content-Type", "application/json"))
	p := expectProblem(t, resp, body, 422, apitypes.CodeValidationFailed)
	if len(p.Errors) == 0 {
		t.Errorf("422 应带逐项说明：%s", body)
	}
	resp, body = do(t, e.unix, http.MethodPost, "/api/test/echo", strings.NewReader(`{"name":"a","mode":"full-access"}`), header("Content-Type", "application/json"))
	expectProblem(t, resp, body, 422, apitypes.CodeValidationFailed)
	resp, body = do(t, e.unix, http.MethodPost, "/api/test/echo", strings.NewReader(`{bad json`), header("Content-Type", "application/json"))
	if resp.StatusCode != 400 && resp.StatusCode != 422 {
		t.Errorf("非法 JSON = %d %s", resp.StatusCode, body)
	}
}

func TestNotFoundMethodNotAllowedAndStatic(t *testing.T) {
	e := newTestEnv(t)
	resp, body := do(t, e.unix, http.MethodGet, "/api/nope", nil)
	expectProblem(t, resp, body, 404, apitypes.CodeNotFound)
	resp, body = do(t, e.unix, http.MethodDelete, "/api/health", nil)
	expectProblem(t, resp, body, 405, apitypes.CodeMethodNotAllowed)
	if allow := resp.Header.Get("Allow"); allow != "GET, HEAD" {
		t.Errorf("Allow = %q", allow)
	}
	resp, body = do(t, e.unix, http.MethodPost, "/sessions/x", nil)
	expectProblem(t, resp, body, 405, apitypes.CodeMethodNotAllowed)
	// 网页（测试不带 webembed 标签，返回「网页未构建」页），不需要认证。
	for _, p := range []string{"/", "/sessions/abc", "/assets/app.js"} {
		resp, body := do(t, e.tcp, http.MethodGet, p, nil)
		if resp.StatusCode != 200 || !strings.Contains(string(body), "网页未构建，先运行 make build") {
			t.Errorf("GET %s = %d %s", p, resp.StatusCode, body)
		}
	}
	// 未认证的 TCP 请求访问不存在的 /api 路径，也先得到 401。
	resp, body = do(t, e.tcp, http.MethodGet, "/api/nope", nil)
	expectProblem(t, resp, body, 401, apitypes.CodeUnauthorized)
}

func TestPanicAndInternalErrors(t *testing.T) {
	e := newTestEnv(t)
	resp, body := do(t, e.unix, http.MethodGet, "/api/test/panic", nil)
	expectProblem(t, resp, body, 500, apitypes.CodeInternal)
	resp, body = do(t, e.unix, http.MethodGet, "/api/test/fail", nil)
	expectProblem(t, resp, body, 500, apitypes.CodeInternal)
	if strings.Contains(string(body), "secret") {
		t.Errorf("500 不能暴露内部错误：%s", body)
	}
	if resp, _ := do(t, e.unix, http.MethodGet, "/api/health", nil); resp.StatusCode != 200 {
		t.Error("panic 之后服务应继续可用")
	}
}

func TestListDirs(t *testing.T) {
	e := newTestEnv(t)
	resp, body := do(t, e.unix, http.MethodGet, "/api/fs/dirs", nil)
	if resp.StatusCode != 200 {
		t.Fatalf("列目录 = %d %s", resp.StatusCode, body)
	}
	var l apitypes.DirListing
	json.Unmarshal(body, &l)
	if l.Path != e.root || l.Parent != nil || len(l.Entries) != 2 || l.Entries[1].Name != "proj" || !l.Entries[1].IsGit {
		t.Errorf("根目录列表 = %s", body)
	}
	if !strings.Contains(string(body), `"parent":null`) {
		t.Errorf("根目录的 parent 应为 null：%s", body)
	}
	_, body = do(t, e.unix, http.MethodGet, "/api/fs/dirs?hidden=1&path="+filepath.Join(e.root, "proj"), nil)
	json.Unmarshal(body, &l)
	if l.Parent == nil || *l.Parent != e.root || len(l.Entries) != 2 {
		t.Errorf("proj 列表（含隐藏目录）= %s", body)
	}
	resp, body = do(t, e.unix, http.MethodGet, "/api/fs/dirs?path=/", nil)
	expectProblem(t, resp, body, 400, apitypes.CodeWorkspaceNotAllowed)
	resp, body = do(t, e.unix, http.MethodGet, "/api/fs/dirs?path="+filepath.Join(e.root, "missing"), nil)
	expectProblem(t, resp, body, 400, apitypes.CodeWorkspaceNotFound)
	resp, body = do(t, e.unix, http.MethodGet, "/api/fs/dirs?path=relative", nil)
	expectProblem(t, resp, body, 400, apitypes.CodeInvalidRequest)
}

func TestOpenAPI(t *testing.T) {
	e := newTestEnv(t)
	resp, body := do(t, e.tcp, http.MethodGet, "/api/openapi.json", nil)
	expectProblem(t, resp, body, 401, apitypes.CodeUnauthorized)
	resp, body = do(t, e.unix, http.MethodGet, "/api/openapi.json", nil)
	var doc struct {
		OpenAPI string `json:"openapi"`
		Info    struct{ Version string }
		Paths   map[string]any
	}
	if err := json.Unmarshal(body, &doc); err != nil || resp.StatusCode != 200 {
		t.Fatalf("openapi.json = %d %v", resp.StatusCode, err)
	}
	if doc.OpenAPI != "3.1.0" || doc.Info.Version != "1" || doc.Paths["/api/health"] == nil || doc.Paths["/auth"] == nil {
		t.Errorf("openapi.json 内容不对：%s", body[:min(len(body), 300)])
	}
	a, err := SpecYAML()
	if err != nil {
		t.Fatal(err)
	}
	b, _ := SpecYAML()
	if string(a) != string(b) {
		t.Error("OpenAPI YAML 应是确定的")
	}
	for _, want := range []string{"version: \"1\"", "openapi: 3.1.0", "application/problem+json", "/api/fs/dirs", "bearerAuth", "operationId: createAuthCode"} {
		if !strings.Contains(string(a), want) {
			t.Errorf("OpenAPI YAML 缺少 %q", want)
		}
	}
	if strings.Contains(string(a), "/api/test/") {
		t.Error("测试操作不应出现在 SpecYAML 里")
	}
}

// sseEvent 是解析出来的一个 SSE 事件。
type sseEvent struct {
	ID, Event, Data string
}

func readSSE(t *testing.T, r *bufio.Reader, stopAt string) []sseEvent {
	t.Helper()
	var out []sseEvent
	var cur sseEvent
	for {
		line, err := r.ReadString('\n')
		if err != nil {
			return out
		}
		line = strings.TrimSuffix(line, "\n")
		switch {
		case line == "":
			out = append(out, cur)
			if cur.Event == stopAt {
				return out
			}
			cur = sseEvent{}
		case strings.HasPrefix(line, "id: "):
			cur.ID = line[4:]
		case strings.HasPrefix(line, "event: "):
			cur.Event = line[7:]
		case strings.HasPrefix(line, "data: "):
			cur.Data += line[6:]
		}
	}
}

func TestSSEReplayAndLive(t *testing.T) {
	e := newTestEnv(t)
	ctx := context.Background()
	now := store.Now()
	if err := e.db.Write(ctx, func(tx *store.Tx) error {
		return tx.InsertSession(ctx, store.Session{ID: "ses_1", AgentID: "mock", Workspace: e.root, Mode: "read-only", Status: "ready", CreatedAt: now, UpdatedAt: now})
	}); err != nil {
		t.Fatal(err)
	}
	publish := func(turn, typ string, i int) {
		ev, _ := events.New("ses_1", turn, typ, map[string]int{"i": i})
		if err := e.bus.Publish(ev); err != nil {
			t.Error(err)
		}
	}
	for i := range 5 {
		publish("trn_1", events.AgentUpdate, i)
	}
	e.bus.Flush(ctx)

	// 断线续传：Last-Event-ID 优先于 ?after=。
	req, _ := http.NewRequest(http.MethodGet, e.tcp.URL+"/api/test/events?after=1", nil)
	req.Header.Set("Authorization", "Bearer "+testToken)
	req.Header.Set("Accept", "text/event-stream")
	req.Header.Set("Last-Event-ID", "2")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 || !strings.HasPrefix(resp.Header.Get("Content-Type"), "text/event-stream") {
		t.Fatalf("SSE 响应 = %d %s", resp.StatusCode, resp.Header.Get("Content-Type"))
	}
	go func() {
		time.Sleep(150 * time.Millisecond) // 让 ping 先出现
		for i := 5; i < 30; i++ {
			publish("trn_1", events.AgentUpdate, i)
		}
		publish("trn_1", events.TurnFinished, 30)
	}()
	got := readSSE(t, bufio.NewReader(resp.Body), events.StreamEnd)
	if len(got) == 0 || got[0].Event != events.StreamSession || got[0].ID != "" {
		t.Fatalf("第一个事件应为不带 id 的 session：%+v", got)
	}
	if last := got[len(got)-1]; last.Event != events.StreamEnd || last.ID != "" {
		t.Fatalf("最后一个事件应为 end：%+v", last)
	}
	var seqs []string
	pings := 0
	for _, ev := range got[1 : len(got)-1] {
		if ev.Event == events.StreamPing {
			if ev.ID != "" || ev.Data != "{}" {
				t.Errorf("ping 不应带 id：%+v", ev)
			}
			pings++
			continue
		}
		var api apitypes.Event
		if err := json.Unmarshal([]byte(ev.Data), &api); err != nil {
			t.Fatalf("事件 data 不是 Event JSON：%q", ev.Data)
		}
		if fmt.Sprint(api.Seq) != ev.ID || api.Type != ev.Event || api.SessionID != "ses_1" || api.TurnID == nil || *api.TurnID != "trn_1" {
			t.Errorf("事件内容不一致：%+v %+v", ev, api)
		}
		seqs = append(seqs, ev.ID)
	}
	want := make([]string, 0, 29)
	for i := 3; i <= 31; i++ {
		want = append(want, fmt.Sprint(i))
	}
	if strings.Join(seqs, ",") != strings.Join(want, ",") {
		t.Errorf("收到的 seq = %v，应为 3..31（不丢不重）", seqs)
	}
	if pings == 0 {
		t.Error("等待期间应收到 ping")
	}

	// ?after= 单独使用；非法值返回 400。
	resp2, body := do(t, e.unix, http.MethodGet, "/api/test/events?after=x", nil)
	expectProblem(t, resp2, body, 400, apitypes.CodeInvalidRequest)
	resp3, body := do(t, e.unix, http.MethodGet, "/api/test/events?after=30", nil)
	got = readSSE(t, bufio.NewReader(strings.NewReader(string(body))), events.StreamEnd)
	if resp3.StatusCode != 200 || len(got) != 3 || got[1].ID != "31" {
		t.Errorf("after=30 的结果 = %+v", got)
	}
}

func TestWantsEventStream(t *testing.T) {
	for accept, want := range map[string]bool{
		"text/event-stream": true, "application/json, text/event-stream;q=0.9": true, "application/json": false, "": false,
	} {
		r := httptest.NewRequest(http.MethodGet, "/", nil)
		r.Header.Set("Accept", accept)
		if WantsEventStream(r) != want {
			t.Errorf("WantsEventStream(%q) = %v", accept, !want)
		}
	}
	if n, err := ResumeAfter(" 7 ", "3"); n != 7 || err != nil {
		t.Errorf("ResumeAfter = %d %v", n, err)
	}
	if n, err := ResumeAfter("", ""); n != 0 || err != nil {
		t.Errorf("ResumeAfter 空 = %d %v", n, err)
	}
	if _, err := ResumeAfter("-1", ""); err == nil {
		t.Error("负数应报错")
	}
}
