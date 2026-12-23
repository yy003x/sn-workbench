//go:build e2e

package e2e

import (
	"bytes"
	"encoding/json"
	"io/fs"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"sn-workbench/apps/internal/apitypes"
)

// 安全：错误的 token、Host、Origin、Content-Type、请求大小；执行器只拿到白名单内的环境变量，
// session/new 的 mcpServers 为空；token 不出现在数据库、日志和测试访问过的网址里。
func TestSecurity(t *testing.T) {
	t.Parallel()
	secrets := []string{"SNW_E2E_SECRET=e2e-secret-value", "OPENAI_API_KEY=sk-e2e-not-a-real-key", "ANTHROPIC_API_KEY=sk-ant-e2e", "GITHUB_TOKEN=ghp_e2e"}
	s := newServer(t, serverOptions{tcp: true, env: secrets, config: map[string]any{"limits": map[string]any{"request_max_bytes": 65536}}})
	s.start()
	port := s.ep.TCP[strings.LastIndex(s.ep.TCP, ":")+1:]
	list := request{via: viaTCP, method: "GET", path: "/api/sessions"}

	// token。
	noToken, badToken := list, list
	noToken.auth, badToken.auth = "-", "Bearer not-the-token"
	for _, r := range []request{noToken, badToken} {
		s.problem(r, http.StatusUnauthorized, apitypes.CodeUnauthorized)
	}
	if res := s.curl(noToken); res.header.Get("WWW-Authenticate") == "" {
		t.Error("401 应带 WWW-Authenticate")
	}
	s.call(list, http.StatusOK, nil)

	// Host：只接受 127.0.0.1、localhost、[::1] 加上实际端口（防 DNS 重绑定）。
	for _, host := range []string{"evil.example:" + port, "evil.example", "127.0.0.1:1"} {
		r := list
		r.headers = []string{"Host: " + host}
		s.problem(r, http.StatusForbidden, apitypes.CodeForbiddenHost)
	}
	for _, host := range []string{"localhost:" + port, "[::1]:" + port} {
		r := list
		r.headers = []string{"Host: " + host}
		s.call(r, http.StatusOK, nil)
	}

	// Origin：跨源的写请求被拒绝（两种方式都是）；同源的可以。
	create := func(via transport) request {
		return request{via: via, method: "POST", path: "/api/sessions", body: s.sessionBody("mock", "", "")}
	}
	for _, via := range []transport{viaTCP, viaUnix} {
		r := create(via)
		r.headers = []string{"Origin: http://evil.example"}
		s.problem(r, http.StatusForbidden, apitypes.CodeForbiddenOrigin)
	}
	sameOrigin := create(viaTCP)
	sameOrigin.headers = []string{"Origin: http://" + s.ep.TCP}
	s.call(sameOrigin, http.StatusCreated, nil)

	// Content-Type：带请求体的写请求必须是 JSON。
	for _, via := range []transport{viaTCP, viaUnix} {
		r := create(via)
		r.ctype = "text/plain"
		s.problem(r, http.StatusUnsupportedMediaType, apitypes.CodeUnsupportedMediaType)
	}

	// 请求大小：超过 request_max_bytes 返回 413。
	big := create(viaTCP)
	big.body = append([]byte(`{"agent":"mock","workspace":"`+s.ws+`","prompt":"`), append(bytes.Repeat([]byte("x"), 70000), `"}`...)...)
	s.problem(big, http.StatusRequestEntityTooLarge, apitypes.CodePayloadTooLarge)

	// 执行器只拿到白名单内的环境变量。
	var env apitypes.TurnResult
	s.call(request{via: viaUnix, method: "POST", path: "/api/sessions?wait=1", body: s.sessionBody("mock", "", "scenario:env")}, http.StatusOK, &env)
	names := strings.Split(deref(env.Turn.ResultText), "\n")
	for _, kv := range secrets {
		name, _, _ := strings.Cut(kv, "=")
		if slices.Contains(names, name) {
			t.Errorf("执行器拿到了白名单之外的 %s", name)
		}
	}
	for _, want := range []string{"HOME", "PATH", "SNW_MOCK_STATE_DIR"} {
		if !slices.Contains(names, want) {
			t.Errorf("执行器应拿到 %s：%v", want, names)
		}
	}
	for _, name := range names {
		if strings.HasPrefix(name, "SN_WORKBENCH_") {
			t.Errorf("执行器拿到了 %s", name)
		}
	}

	// session/new 的 mcpServers 一律为空。
	news := s.mockCalls("session/new")
	if len(news) == 0 {
		t.Error("mock 没有记录 session/new")
	}
	for _, c := range news {
		var p struct {
			MCPServers json.RawMessage `json:"mcpServers"`
		}
		json.Unmarshal(c.Params, &p)
		if string(p.MCPServers) != "[]" {
			t.Errorf("mcpServers = %s", p.MCPServers)
		}
	}

	// 登录网址只带一次性登录码。
	out, _, code := s.run("open", "--print-url")
	if code != 0 || !strings.Contains(out, "/auth?code=") {
		t.Fatalf("open --print-url = %d %q", code, out)
	}
	s.recordURL(strings.TrimSpace(out))

	// token 不出现在网址、数据库、日志和执行器的记录里（停止服务后检查，WAL 已合并）。
	s.stop()
	for _, u := range s.recordedURLs() {
		if strings.Contains(u, s.token) {
			t.Errorf("网址里有 token：%s", u)
		}
	}
	scanned := 0
	for _, dir := range []string{s.dataDir, s.mockState} {
		filepath.WalkDir(dir, func(path string, d fs.DirEntry, err error) error {
			if err != nil || d.IsDir() || path == s.paths().Token {
				return nil
			}
			data, err := os.ReadFile(path)
			if err != nil {
				return nil
			}
			scanned++
			if bytes.Contains(data, []byte(s.token)) {
				t.Errorf("%s 里有 token", path)
			}
			return nil
		})
	}
	if scanned < 3 {
		t.Errorf("只检查了 %d 个文件，应至少包括数据库和日志", scanned)
	}
	if _, err := os.Stat(s.paths().ServerLog); err != nil {
		t.Errorf("没有 server.log：%v", err)
	}
}
