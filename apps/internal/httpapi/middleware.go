package httpapi

import (
	"crypto/subtle"
	"encoding/json"
	"log/slog"
	"mime"
	"net"
	"net/http"
	"net/url"
	"path"
	"runtime/debug"
	"strings"
	"time"

	"github.com/danielgtaylor/huma/v2"

	"sn-workbench/apps/internal/apitypes"
)

// responseRecorder 记录状态码和写出的字节数。它实现 Unwrap 和 Flush，
// http.ResponseController（SSE 的刷新和写超时）可以穿过它找到底层连接。
type responseRecorder struct {
	http.ResponseWriter
	status      int
	bytes       int64
	wroteHeader bool
}

func (r *responseRecorder) WriteHeader(code int) {
	if !r.wroteHeader {
		r.status, r.wroteHeader = code, true
	}
	r.ResponseWriter.WriteHeader(code)
}

func (r *responseRecorder) Write(b []byte) (int, error) {
	if !r.wroteHeader {
		r.status, r.wroteHeader = http.StatusOK, true
	}
	n, err := r.ResponseWriter.Write(b)
	r.bytes += int64(n)
	return n, err
}

func (r *responseRecorder) Flush() {
	if !r.wroteHeader {
		r.status, r.wroteHeader = http.StatusOK, true
	}
	http.NewResponseController(r.ResponseWriter).Flush()
}

func (r *responseRecorder) Unwrap() http.ResponseWriter { return r.ResponseWriter }

// 1. 恢复 panic：记录堆栈，还没开始写响应时返回 500。
func (s *Server) recoverPanics(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		rec := &responseRecorder{ResponseWriter: w}
		defer func() {
			v := recover()
			if v == nil {
				return
			}
			if v == http.ErrAbortHandler {
				panic(v)
			}
			s.log.Error("处理请求时 panic", "method", r.Method, "path", r.URL.Path, "panic", v, "stack", string(debug.Stack()))
			if !rec.wroteHeader {
				writeProblem(rec, apitypes.NewProblem(http.StatusInternalServerError, apitypes.CodeInternal, "服务内部错误"))
			}
		}()
		next.ServeHTTP(rec, r)
	})
}

// 2. 请求日志：只记方法、路径、状态码、字节数和耗时，不记查询参数和请求头（可能含登录码或 token）。
func (s *Server) logRequests(t Transport, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		rec, ok := w.(*responseRecorder)
		if !ok {
			rec = &responseRecorder{ResponseWriter: w}
		}
		next.ServeHTTP(rec, r)
		level := slog.LevelInfo
		if r.URL.Path == "/api/health" {
			level = slog.LevelDebug // status、start 会频繁探测
		}
		status := rec.status
		if !rec.wroteHeader {
			status = http.StatusOK
		}
		s.log.Log(r.Context(), level, "http", "transport", t.String(), "method", r.Method, "path", r.URL.Path,
			"status", status, "bytes", rec.bytes, "ms", time.Since(start).Milliseconds())
	})
}

// 3. Host 校验（只针对 TCP）：常用回环主机或连接实际使用的回环地址，端口必须一致。
func (s *Server) checkHost(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !hostAllowed(r) {
			writeProblem(w, apitypes.NewProblem(http.StatusForbidden, apitypes.CodeForbiddenHost,
				"Host 必须是服务监听的回环地址或 localhost 加上服务监听的端口"))
			return
		}
		next.ServeHTTP(w, r)
	})
}

func hostAllowed(r *http.Request) bool {
	local, ok := r.Context().Value(http.LocalAddrContextKey).(net.Addr)
	if !ok {
		return false
	}
	localHost, port, err := net.SplitHostPort(local.String())
	if err != nil {
		return false
	}
	host, hostPort, err := net.SplitHostPort(r.Host)
	if err != nil || hostPort != port {
		return false
	}
	switch strings.ToLower(host) {
	case "127.0.0.1", "localhost", "::1":
		return true
	}
	ip := net.ParseIP(host)
	return ip.IsLoopback() && ip.Equal(net.ParseIP(localHost))
}

// 访问级别。
type access int

const (
	accessPublic     access = iota // 不需要认证
	accessBearerOnly               // TCP 上只接受 Bearer token
	accessAuthed                   // TCP 上接受 Bearer token 或 cookie
)

// classify 按清理后的路径判断访问级别，避免用 ../ 或重复的 / 绕过。
func classify(r *http.Request) access {
	p := path.Clean("/" + r.URL.Path)
	switch {
	case p == "/api/health":
		return accessPublic
	case p == "/api/auth/code":
		return accessBearerOnly
	case isAPIPath(p):
		return accessAuthed
	}
	return accessPublic // 静态网页和 /auth
}

// 4. 认证：Unix socket 不需要；TCP 需要 Bearer token 或有效 cookie（/api/auth/code 不接受 cookie）。
func (s *Server) authenticate(t Transport, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		level := classify(r)
		if t == TransportUnix || level == accessPublic {
			next.ServeHTTP(w, r)
			return
		}
		ok := s.bearerValid(r)
		if !ok && level == accessAuthed {
			ok = s.cookieValid(r)
		}
		if !ok {
			w.Header().Set("WWW-Authenticate", `Bearer realm="sn-workbench"`)
			detail := "需要 Authorization: Bearer <token>，或先运行 sn-workbench open 在浏览器里登录"
			if level == accessBearerOnly {
				detail = "这个接口只接受 Unix socket 或 Authorization: Bearer <token>"
			}
			writeProblem(w, apitypes.NewProblem(http.StatusUnauthorized, apitypes.CodeUnauthorized, detail))
			return
		}
		next.ServeHTTP(w, r)
	})
}

func (s *Server) bearerValid(r *http.Request) bool {
	if s.deps.Token == "" {
		return false
	}
	scheme, token, ok := strings.Cut(r.Header.Get("Authorization"), " ")
	if !ok || !strings.EqualFold(scheme, "Bearer") {
		return false
	}
	return subtle.ConstantTimeCompare([]byte(strings.TrimSpace(token)), []byte(s.deps.Token)) == 1
}

func (s *Server) cookieValid(r *http.Request) bool {
	if s.deps.Token == "" {
		return false
	}
	for _, c := range r.CookiesNamed(SessionCookieName) {
		if subtle.ConstantTimeCompare([]byte(c.Value), []byte(s.cookieValue)) == 1 {
			return true
		}
	}
	return false
}

// isWrite 判断是不是写请求。
func isWrite(method string) bool {
	switch method {
	case http.MethodPost, http.MethodPut, http.MethodPatch, http.MethodDelete:
		return true
	}
	return false
}

// 5. 写请求：带 Origin 时必须与目标同源；带请求体时 Content-Type 必须是 application/json。
// 没有请求体的写请求（如 DELETE、无参数的 POST）不要求 Content-Type。
func (s *Server) guardWrites(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !isWrite(r.Method) {
			next.ServeHTTP(w, r)
			return
		}
		if origin := r.Header.Get("Origin"); origin != "" && !sameOrigin(origin, r.Host) {
			writeProblem(w, apitypes.NewProblem(http.StatusForbidden, apitypes.CodeForbiddenOrigin, "跨站的写请求被拒绝：Origin 必须与服务同源"))
			return
		}
		if hasBody(r) && !isJSON(r.Header.Get("Content-Type")) {
			writeProblem(w, apitypes.NewProblem(http.StatusUnsupportedMediaType, apitypes.CodeUnsupportedMediaType, "写请求的 Content-Type 必须是 application/json"))
			return
		}
		next.ServeHTTP(w, r)
	})
}

func sameOrigin(origin, host string) bool {
	u, err := url.Parse(origin)
	if err != nil || u.Scheme != "http" || u.Host == "" || u.Path != "" || u.User != nil {
		return false
	}
	return strings.EqualFold(u.Host, host)
}

func hasBody(r *http.Request) bool {
	return r.ContentLength > 0 || (r.ContentLength < 0 && r.Body != nil && r.Body != http.NoBody)
}

func isJSON(contentType string) bool {
	mt, _, err := mime.ParseMediaType(contentType)
	return err == nil && mt == "application/json"
}

// 6. 请求体大小限制：超过 request_max_bytes 返回 413。
func (s *Server) limitBody(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		limit := s.requestMaxBytes()
		if r.ContentLength > limit {
			writeProblem(w, apitypes.Problemf(http.StatusRequestEntityTooLarge, apitypes.CodePayloadTooLarge, "请求体超过 %d 字节", limit))
			return
		}
		if r.Body != nil && r.Body != http.NoBody {
			r.Body = http.MaxBytesReader(w, r.Body, limit)
		}
		next.ServeHTTP(w, r)
	})
}

func (s *Server) requestMaxBytes() int64 {
	if s.deps.Config != nil && s.deps.Config.Limits.RequestMaxBytes > 0 {
		return s.deps.Config.Limits.RequestMaxBytes
	}
	return 1 << 20
}

// writeProblem 写出 application/problem+json 错误。
func writeProblem(w http.ResponseWriter, p *apitypes.Problem) {
	h := w.Header()
	h.Set("Content-Type", apitypes.ProblemContentType)
	h.Set("Cache-Control", "no-store")
	h.Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(p.Status)
	json.NewEncoder(w).Encode(p)
}

// newHumaError 替换 huma.NewError：Huma 产生的错误（参数校验、请求体过大等）也变成带错误码的问题详情。
// 5xx 不带内部错误的细节。
func newHumaError(status int, msg string, errs ...error) huma.StatusError {
	switch status {
	case http.StatusRequestEntityTooLarge:
		msg = "请求体超过大小限制"
	case http.StatusUnprocessableEntity:
		msg = "请求校验失败"
	}
	if status >= 500 {
		return apitypes.NewProblem(status, "", "服务内部错误")
	}
	p := apitypes.NewProblem(status, "", msg)
	for _, err := range errs {
		if err == nil {
			continue
		}
		if d, ok := err.(huma.ErrorDetailer); ok {
			ed := d.ErrorDetail()
			p.Errors = append(p.Errors, apitypes.ProblemDetail{Message: ed.Message, Location: ed.Location, Value: ed.Value})
			continue
		}
		p.Errors = append(p.Errors, apitypes.ProblemDetail{Message: err.Error()})
	}
	return p
}
