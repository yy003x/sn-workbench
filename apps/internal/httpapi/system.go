package httpapi

import (
	"context"
	"errors"
	"net/http"
	"slices"

	"github.com/danielgtaylor/huma/v2"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/workspace"
)

type healthOutput struct {
	Body apitypes.Health
}

type configOutput struct {
	Body apitypes.Config
}

type listDirsInput struct {
	Path   string `query:"path" doc:"要列出的目录，必须在允许的工作区根目录内；为空时取第一个根目录"`
	Hidden bool   `query:"hidden" doc:"是否包含以 . 开头的目录"`
}

type listDirsOutput struct {
	Body apitypes.DirListing
}

func (s *Server) registerSystem() {
	register(s, huma.Operation{
		OperationID: "getHealth",
		Method:      http.MethodGet,
		Path:        "/api/health",
		Summary:     "健康检查",
		Description: "不需要认证。",
		Tags:        []string{"system"},
		Security:    securityNone,
	}, s.getHealth)

	register(s, huma.Operation{
		OperationID: "getConfig",
		Method:      http.MethodGet,
		Path:        "/api/config",
		Summary:     "生效的配置",
		Description: "含解析后的 data_dir、root_dir 和实际的监听地址，不含 token。",
		Tags:        []string{"system"},
		Errors:      []int{http.StatusUnauthorized},
	}, s.getConfig)

	register(s, huma.Operation{
		OperationID: "listDirs",
		Method:      http.MethodGet,
		Path:        "/api/fs/dirs",
		Summary:     "列出子目录",
		Description: "用于选择工作区。只列目录，`is_git` 表示目录下有 .git；指向根目录之外的符号链接不列出。" +
			"路径不在允许的根目录内返回 400 workspace_not_allowed，不存在返回 400 workspace_not_found。",
		Tags:   []string{"fs"},
		Errors: []int{http.StatusBadRequest, http.StatusUnauthorized},
	}, s.listDirs)

	s.mux.HandleFunc("GET /api/openapi.json", s.serveOpenAPI)
	s.api.OpenAPI().AddOperation(&huma.Operation{
		OperationID: "getOpenAPI",
		Method:      http.MethodGet,
		Path:        "/api/openapi.json",
		Summary:     "OpenAPI 文档",
		Description: "本文档的 JSON 形式（OpenAPI 3.1）。",
		Tags:        []string{"system"},
		Responses: map[string]*huma.Response{
			"200": {
				Description: "OpenAPI 文档",
				Content:     map[string]*huma.MediaType{"application/json": {Schema: &huma.Schema{Type: huma.TypeObject}}},
			},
		},
	})
}

func (s *Server) getHealth(context.Context, *struct{}) (*healthOutput, error) {
	uptime := s.now().Sub(s.deps.StartedAt)
	if s.deps.StartedAt.IsZero() || uptime < 0 {
		uptime = 0
	}
	return &healthOutput{Body: apitypes.Health{OK: true, Version: s.deps.Version, UptimeS: int64(uptime.Seconds())}}, nil
}

func (s *Server) getConfig(context.Context, *struct{}) (*configOutput, error) {
	cfg := s.deps.Config
	if cfg == nil {
		return nil, errors.New("配置未加载")
	}
	return &configOutput{Body: ConfigView(cfg, s.deps.TCPAddr())}, nil
}

// ConfigView 把生效的配置转换为 API 结构；tcpAddr 是实际的 TCP 监听地址。
func ConfigView(cfg *config.Config, tcpAddr string) apitypes.Config {
	allow := slices.Clone(cfg.AgentEnv.Allow)
	if allow == nil {
		allow = []string{}
	}
	roots := slices.Clone(cfg.WorkspaceRoots)
	if roots == nil {
		roots = []string{}
	}
	return apitypes.Config{
		DataDir:        cfg.DataDir,
		ConfigFile:     cfg.Source,
		Listen:         apitypes.ConfigListen{TCP: tcpAddr, Unix: cfg.SocketPath},
		RootDir:        cfg.RootDir,
		WorkspaceRoots: roots,
		AgentsFile:     cfg.AgentsFile,
		AgentEnv:       apitypes.ConfigAgentEnv{Allow: allow},
		Policy:         apitypes.ConfigPolicy{AllowFullAccess: cfg.Policy.AllowFullAccess, AllowFetch: cfg.Policy.AllowFetch},
		Limits: apitypes.ConfigLimits{
			MaxRunningTurns: cfg.Limits.MaxRunningTurns,
			MaxLiveSessions: cfg.Limits.MaxLiveSessions,
			MaxQueuedTurns:  cfg.Limits.MaxQueuedTurns,
			IdleTimeout:     cfg.Limits.IdleTimeout.String(),
			ApprovalTimeout: cfg.Limits.ApprovalTimeout.String(),
			MaxWait:         cfg.Limits.MaxWait.String(),
			PromptMaxBytes:  cfg.Limits.PromptMaxBytes,
			RequestMaxBytes: cfg.Limits.RequestMaxBytes,
		},
	}
}

func (s *Server) listDirs(_ context.Context, in *listDirsInput) (*listDirsOutput, error) {
	if s.deps.Roots == nil {
		return nil, errors.New("工作区根目录未配置")
	}
	l, err := s.deps.Roots.ListDirs(in.Path, in.Hidden)
	if err != nil {
		return nil, WorkspaceProblem(err)
	}
	out := apitypes.DirListing{Path: l.Path, Parent: apitypes.OptString(l.Parent), Entries: make([]apitypes.DirEntry, 0, len(l.Entries))}
	for _, e := range l.Entries {
		out.Entries = append(out.Entries, apitypes.DirEntry{Name: e.Name, Path: e.Path, IsGit: e.IsGit})
	}
	return &listDirsOutput{Body: out}, nil
}

// WorkspaceProblem 把 workspace 包的错误转换为 API 错误；不认识的错误原样返回（记日志并返回 500）。
func WorkspaceProblem(err error) error {
	switch {
	case errors.Is(err, workspace.ErrNotAllowed):
		return apitypes.NewProblem(http.StatusBadRequest, apitypes.CodeWorkspaceNotAllowed, "路径不在允许的工作区根目录内（workspace_roots）")
	case errors.Is(err, workspace.ErrNotFound):
		return apitypes.NewProblem(http.StatusBadRequest, apitypes.CodeWorkspaceNotFound, "路径不存在")
	case errors.Is(err, workspace.ErrNotDir):
		return apitypes.NewProblem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "路径不是目录")
	case errors.Is(err, workspace.ErrNotAbs):
		return apitypes.NewProblem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "路径必须是绝对路径")
	}
	return err
}

func (s *Server) serveOpenAPI(w http.ResponseWriter, _ *http.Request) {
	data, err := s.OpenAPIJSON()
	if err != nil {
		s.log.Error("生成 OpenAPI 文档失败", "err", err)
		writeProblem(w, apitypes.NewProblem(http.StatusInternalServerError, apitypes.CodeInternal, "生成 OpenAPI 文档失败"))
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-cache")
	w.Write(data)
}
