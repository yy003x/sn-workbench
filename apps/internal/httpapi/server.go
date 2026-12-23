// Package httpapi 是服务层的 HTTP API：Huma 操作、中间件、SSE、网页登录和静态网页。
//
// 同一个 Server 同时服务 Unix socket 和 TCP 两个监听，Handler(transport) 为每个监听生成各自的处理链，
// 中间件据此区分认证规则（执行计划 §8）。
package httpapi

import (
	"context"
	"encoding/json"
	"log/slog"
	"net"
	"net/http"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/danielgtaylor/huma/v2"
	"github.com/danielgtaylor/huma/v2/adapters/humago"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/events"
	"sn-workbench/apps/internal/session"
	"sn-workbench/apps/internal/store"
	"sn-workbench/apps/internal/webui"
	"sn-workbench/apps/internal/workspace"
)

// SpecVersion 是 OpenAPI 文档的 info.version，固定为 1，不随可执行文件的版本变化。
const SpecVersion = "1"

// Transport 是请求进来的监听类型。
type Transport int

const (
	// TransportUnix 是 Unix socket，不需要认证。
	TransportUnix Transport = iota
	// TransportTCP 是 TCP，需要 Bearer token 或 cookie，并校验 Host。
	TransportTCP
)

func (t Transport) String() string {
	if t == TransportTCP {
		return "tcp"
	}
	return "unix"
}

// Deps 是 Server 依赖的组件。导出 OpenAPI 文档时可以全部留空：注册操作时不会访问它们。
type Deps struct {
	Config    *config.Config
	Version   string
	StartedAt time.Time
	// Token 是 <数据目录>/token 的内容（十六进制字符串）。
	Token string
	Store *store.DB
	Bus   *events.Bus
	Roots *workspace.Roots
	// Logger 为 nil 时丢弃日志。
	Logger *slog.Logger
	// TCPAddr 返回实际的 TCP 监听地址（host:port），没有开 TCP 时返回空字符串。
	TCPAddr func() string
	// PingInterval 是 SSE 心跳间隔，默认 15 秒。
	PingInterval time.Duration
	// Now 默认 time.Now。
	Now func() time.Time
}

// Server 是 HTTP API。
type Server struct {
	deps        Deps
	log         *slog.Logger
	mux         *http.ServeMux
	api         huma.API
	web         http.Handler
	codes       *authCodes
	cookieValue string

	specOnce sync.Once
	specJSON []byte
	specErr  error

	sessions atomic.Pointer[session.Manager]
}

func init() {
	// 错误统一为 application/problem+json，并带上错误码。
	huma.NewError = newHumaError
	// 列表字段在响应里总是数组，不会是 null。
	huma.DefaultArrayNullable = false
}

// New 创建 Server 并注册全部操作。
func New(deps Deps) *Server {
	if deps.Logger == nil {
		deps.Logger = slog.New(slog.DiscardHandler)
	}
	if deps.Now == nil {
		deps.Now = time.Now
	}
	if deps.PingInterval <= 0 {
		deps.PingInterval = 15 * time.Second
	}
	if deps.TCPAddr == nil {
		deps.TCPAddr = func() string { return "" }
	}
	s := &Server{
		deps:        deps,
		log:         deps.Logger,
		mux:         http.NewServeMux(),
		web:         webui.Handler(),
		cookieValue: SessionCookieValue(deps.Token),
	}
	s.codes = newAuthCodes(deps.Now)
	s.api = humago.New(s.mux, apiConfig())
	s.registerSystem()
	s.registerAuth()
	s.registerAgents()
	s.registerSessions()
	s.mux.HandleFunc("/", s.fallback)
	return s
}

// API 返回 Huma API，用来注册更多操作（会话等）。
func (s *Server) API() huma.API { return s.api }

// Mux 返回底层的 ServeMux，用来注册不经 Huma 的处理器。
func (s *Server) Mux() *http.ServeMux { return s.mux }

// Deps 返回 Server 的依赖。
func (s *Server) Deps() Deps { return s.deps }

// Handler 返回某个监听使用的处理链（中间件顺序见执行计划 §8）。
func (s *Server) Handler(t Transport) http.Handler {
	var h http.Handler = s.mux
	h = s.limitBody(h)
	h = s.guardWrites(h)
	h = s.authenticate(t, h)
	if t == TransportTCP {
		h = s.checkHost(h)
	}
	h = s.logRequests(t, h)
	h = s.recoverPanics(h)
	return h
}

// HTTPServer 返回某个监听使用的 http.Server。base 结束时，所有请求（包括 SSE）的 context 随之结束。
// 不设置 WriteTimeout：SSE 是长连接，写超时由 SSE 写入器逐次设置。
func (s *Server) HTTPServer(t Transport, base context.Context) *http.Server {
	return &http.Server{
		Handler:           s.Handler(t),
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       120 * time.Second,
		MaxHeaderBytes:    64 << 10,
		BaseContext:       func(net.Listener) context.Context { return base },
		ErrorLog:          slog.NewLogLogger(s.log.Handler(), slog.LevelWarn),
	}
}

// OpenAPIJSON 返回 OpenAPI 文档（JSON）。在第一次调用时生成并缓存，之后不再注册新操作。
func (s *Server) OpenAPIJSON() ([]byte, error) {
	s.specOnce.Do(func() { s.specJSON, s.specErr = json.Marshal(s.api.OpenAPI()) })
	return s.specJSON, s.specErr
}

// OpenAPIYAML 返回 OpenAPI 文档（YAML），内容是确定的：同样的代码总是得到同样的输出。
func (s *Server) OpenAPIYAML() ([]byte, error) { return s.api.OpenAPI().YAML() }

// SpecYAML 返回完整的 OpenAPI 文档（YAML），不需要数据目录，也不需要运行中的服务。
func SpecYAML() ([]byte, error) { return New(Deps{}).OpenAPIYAML() }

var (
	// securityNone 表示不需要认证。
	securityNone = []map[string][]string{{}}
	// securityBearer 表示 TCP 上只接受 Bearer token（不接受 cookie）。
	securityBearer = []map[string][]string{{"bearerAuth": {}}}
)

func apiConfig() huma.Config {
	cfg := huma.DefaultConfig("sn-workbench", SpecVersion)
	// 不要 $schema 字段和 Link 头，不要内置的文档页和 /schemas。
	cfg.CreateHooks = nil
	cfg.OpenAPIPath, cfg.DocsPath, cfg.SchemasPath = "", "", ""
	cfg.Formats = map[string]huma.Format{
		"application/json": huma.DefaultJSONFormat,
		"json":             huma.DefaultJSONFormat,
	}
	cfg.Info.Description = "sn-workbench 服务层的 HTTP API。\n\n" +
		"- Unix socket 不需要认证；TCP 需要 `Authorization: Bearer <token>`，或网页登录后的 cookie。\n" +
		"- 写请求带 Origin 时必须同源，请求体必须是 `application/json`。\n" +
		"- 错误统一为 `application/problem+json`，`code` 字段给程序判断。"
	cfg.Components.SecuritySchemes = map[string]*huma.SecurityScheme{
		"bearerAuth": {
			Type:        "http",
			Scheme:      "bearer",
			Description: "TCP 连接使用数据目录下 token 文件的内容。Unix socket 不需要认证。",
		},
		"cookieAuth": {
			Type:        "apiKey",
			In:          "cookie",
			Name:        SessionCookieName,
			Description: "网页登录后由 GET /auth 设置。",
		},
	}
	cfg.Security = []map[string][]string{{"bearerAuth": {}}, {"cookieAuth": {}}}
	cfg.Tags = []*huma.Tag{
		{Name: "system", Description: "服务状态和配置"},
		{Name: "auth", Description: "网页登录"},
		{Name: "fs", Description: "工作区目录浏览"},
		{Name: "agents", Description: "执行器：可用性和能力探测"},
		{Name: "sessions", Description: "会话、轮次、事件和审批"},
	}
	return cfg
}

// register 注册一个 Huma 操作。
//
//   - 请求体大小由中间件统一按 request_max_bytes 限制，这里关掉 Huma 自己的限制；
//   - handler 返回的普通 error 记入日志，响应只给出 500 internal，不暴露内部细节；
//     需要特定状态码和错误码时返回 *apitypes.Problem。
func register[I, O any](s *Server, op huma.Operation, h func(context.Context, *I) (*O, error)) {
	op.MaxBodyBytes = -1
	huma.Register(s.api, op, func(ctx context.Context, in *I) (*O, error) {
		out, err := h(ctx, in)
		if err != nil {
			if _, ok := err.(huma.StatusError); !ok {
				s.log.Error("处理请求失败", "op", op.OperationID, "err", err)
				return nil, apitypes.NewProblem(http.StatusInternalServerError, apitypes.CodeInternal, "服务内部错误")
			}
		}
		return out, err
	})
}

// fallback 处理没有匹配到任何操作的请求：/api 下返回 404 或 405（问题详情），其他 GET、HEAD 返回网页。
func (s *Server) fallback(w http.ResponseWriter, r *http.Request) {
	if isAPIPath(r.URL.Path) {
		if allow := s.allowedMethods(r); len(allow) > 0 {
			w.Header().Set("Allow", strings.Join(allow, ", "))
			writeProblem(w, apitypes.Problemf(http.StatusMethodNotAllowed, "", "%s 不支持 %s 方法", r.URL.Path, r.Method))
			return
		}
		writeProblem(w, apitypes.Problemf(http.StatusNotFound, "", "接口不存在：%s", r.URL.Path))
		return
	}
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		writeProblem(w, apitypes.Problemf(http.StatusMethodNotAllowed, "", "%s 不支持 %s 方法", r.URL.Path, r.Method))
		return
	}
	s.web.ServeHTTP(w, r)
}

// allowedMethods 返回能匹配到这个路径的方法。
func (s *Server) allowedMethods(r *http.Request) []string {
	var out []string
	for _, m := range []string{http.MethodGet, http.MethodHead, http.MethodPost, http.MethodPut, http.MethodPatch, http.MethodDelete} {
		probe := &http.Request{Method: m, URL: r.URL, Host: r.Host, Header: http.Header{}}
		if _, pattern := s.mux.Handler(probe); pattern != "" && pattern != "/" {
			out = append(out, m)
		}
	}
	return slices.Compact(out)
}

func isAPIPath(p string) bool { return p == "/api" || strings.HasPrefix(p, "/api/") }

func (s *Server) now() time.Time { return s.deps.Now() }
