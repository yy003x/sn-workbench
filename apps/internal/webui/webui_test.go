package webui

import (
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"testing/fstest"
)

func get(t *testing.T, h http.Handler, method, path string) (*http.Response, string) {
	t.Helper()
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(method, path, nil))
	resp := rec.Result()
	body, _ := io.ReadAll(resp.Body)
	return resp, string(body)
}

func TestSPA(t *testing.T) {
	h := handlerFor(fstest.MapFS{
		"index.html":          {Data: []byte("<html>app</html>")},
		"assets/index-abc.js": {Data: []byte("console.log(1)")},
		"favicon.svg":         {Data: []byte("<svg/>")},
		"assets/nested/x.css": {Data: []byte("body{}")},
	})
	cases := []struct {
		path, body, cache string
		status            int
	}{
		{"/", "<html>app</html>", "no-cache", 200},
		{"/sessions/ses_1", "<html>app</html>", "no-cache", 200},
		{"/index.html", "<html>app</html>", "no-cache", 200},
		{"/assets/index-abc.js", "console.log(1)", "public, max-age=31536000, immutable", 200},
		{"/assets/nested/x.css", "body{}", "public, max-age=31536000, immutable", 200},
		{"/favicon.svg", "<svg/>", "no-cache", 200},
		{"/assets/missing.js", "", "", 404},
		{"/../../etc/passwd", "<html>app</html>", "no-cache", 200}, // 只在嵌入的文件里查找，越界路径回退到 index.html
		{"/assets", "<html>app</html>", "no-cache", 200},
	}
	for _, c := range cases {
		resp, body := get(t, h, http.MethodGet, c.path)
		if resp.StatusCode != c.status || (c.body != "" && body != c.body) || (c.cache != "" && resp.Header.Get("Cache-Control") != c.cache) {
			t.Errorf("GET %s = %d %q cache=%q", c.path, resp.StatusCode, body, resp.Header.Get("Cache-Control"))
		}
	}
	resp, body := get(t, h, http.MethodHead, "/sessions/x")
	if resp.StatusCode != 200 || body != "" {
		t.Errorf("HEAD = %d %q", resp.StatusCode, body)
	}
}

func TestNotBuilt(t *testing.T) {
	if Embedded() {
		t.Skip("用 webembed 标签构建时网页已嵌入")
	}
	resp, body := get(t, Handler(), http.MethodGet, "/anything")
	if resp.StatusCode != 200 || !strings.Contains(body, "网页未构建，先运行 make build") || !strings.HasPrefix(resp.Header.Get("Content-Type"), "text/html") {
		t.Errorf("未构建页 = %d %q", resp.StatusCode, body)
	}
}
