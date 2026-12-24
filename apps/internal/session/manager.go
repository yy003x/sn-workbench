//go:build unix

// Package session 是会话层（执行计划 §6、§9、§10）：会话和轮次的状态机、每个会话的串行队列、全局并发上限、
// 执行器进程的启动和续接、审批、取消、空闲回收、在线进程上限、重启恢复和优雅退出。
//
// 每个会话在内存里有一个 live 对象（第一次用到时从库里载入），队列里有轮次时由一个工作协程依次执行。
// 库是唯一的事实来源：状态先写库，再发事件。
package session

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"log/slog"
	"net/http"
	"os"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode/utf8"

	"sn-workbench/apps/internal/acpclient"
	"sn-workbench/apps/internal/agents"
	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/events"
	"sn-workbench/apps/internal/store"
	"sn-workbench/apps/internal/workspace"
)

// 时限（执行计划 §10）。
const (
	// HandshakeTimeout 是 initialize、session/new、resume、load 各自的时限。
	HandshakeTimeout = 60 * time.Second
	// ConfigTimeout 是 set_mode、set_config_option 各自的时限。
	ConfigTimeout = 60 * time.Second
	// CancelGrace 是发出 session/cancel 后等轮次结束的时间，超时向进程组发 SIGTERM。
	CancelGrace = 5 * time.Second
	// KillGrace 是 SIGTERM 之后再等的时间，超时发 SIGKILL。
	KillGrace = 5 * time.Second
	// CloseRequestTimeout 是 session/close 的时限。
	CloseRequestTimeout = 5 * time.Second
	// RecentTurns 是会话详情里返回的轮次数。
	RecentTurns = 20
	// CrashTailLines 是进程崩溃时错误信息里附带的 stderr 行数。
	CrashTailLines = 10
	// TitleMaxRunes 是从指令推出的标题的最大长度。
	TitleMaxRunes = 80
)

// Options 是 New 的参数。
type Options struct {
	Config  *config.Config
	Store   *store.DB
	Bus     *events.Bus
	Catalog *agents.Catalog
	Roots   *workspace.Roots
	Paths   config.Paths
	// Version 是 initialize 里 clientInfo.version。
	Version string
	Logger  *slog.Logger
}

// Manager 管理全部会话。
type Manager struct {
	cfg     *config.Config
	db      *store.DB
	bus     *events.Bus
	cat     *agents.Catalog
	roots   *workspace.Roots
	paths   config.Paths
	version string
	log     *slog.Logger

	slots     chan struct{} // 全局运行中轮次的名额（max_running_turns）
	liveSlots chan struct{} // 启动前占用，进程退出后释放（max_live_sessions）
	admitting chan struct{} // 只有队首等待者负责回收空闲进程
	idleReady chan struct{}
	stop      chan struct{} // 开始退出时关闭
	stopCtx   context.Context
	cancel    context.CancelFunc
	closing   atomic.Bool
	wg        sync.WaitGroup // 工作协程和其他后台协程

	mu       sync.Mutex
	sessions map[string]*live

	// deleted 是已经删除的会话（会话 ID 不会重复使用）。publish 在读锁下检查它再把事件交给事件总线，
	// Delete 在写锁下登记，所以登记之后 Flush 一次，库里就不会再出现这个会话的事件；load 也不再载入它们。
	deletedMu sync.RWMutex
	deleted   map[string]struct{}
}

// New 创建会话管理器。调用 Recover 之后才开始执行排队的轮次。
func New(opts Options) *Manager {
	if opts.Logger == nil {
		opts.Logger = slog.New(slog.DiscardHandler)
	}
	ctx, cancel := context.WithCancel(context.Background())
	return &Manager{
		cfg:       opts.Config,
		db:        opts.Store,
		bus:       opts.Bus,
		cat:       opts.Catalog,
		roots:     opts.Roots,
		paths:     opts.Paths,
		version:   opts.Version,
		log:       opts.Logger,
		slots:     make(chan struct{}, max(1, opts.Config.Limits.MaxRunningTurns)),
		liveSlots: make(chan struct{}, max(1, opts.Config.Limits.MaxLiveSessions)),
		admitting: make(chan struct{}, 1),
		idleReady: make(chan struct{}, 1),
		stop:      make(chan struct{}),
		stopCtx:   ctx,
		cancel:    cancel,
		sessions:  map[string]*live{},
		deleted:   map[string]struct{}{},
	}
}

// Catalog 返回执行器目录。
func (m *Manager) Catalog() *agents.Catalog { return m.cat }

func problem(status int, code, format string, args ...any) *apitypes.Problem {
	return apitypes.Problemf(status, code, format, args...)
}

func notFound(what, id string) *apitypes.Problem {
	return problem(http.StatusNotFound, apitypes.CodeNotFound, "%s不存在：%s", what, id)
}

func (m *Manager) checkOpen() error {
	if m.closing.Load() {
		return problem(http.StatusServiceUnavailable, apitypes.CodeUnavailable, "服务正在退出")
	}
	return nil
}

// publish 发布事件（异步写库后推送）。事件总线已关闭或会话已删除时忽略。
func (m *Manager) publish(sessionID, turnID, typ string, data any) {
	ev, err := events.New(sessionID, turnID, typ, data)
	if err != nil {
		m.log.Error("事件编码失败", "type", typ, "err", err)
		return
	}
	m.deletedMu.RLock()
	defer m.deletedMu.RUnlock()
	if _, gone := m.deleted[sessionID]; gone {
		return
	}
	if err := m.bus.Publish(ev); err != nil && !errors.Is(err, events.ErrClosed) {
		m.log.Error("发布事件失败", "type", typ, "err", err)
	}
}

// write 执行一个写事务；服务退出过程中也要写完，所以不用请求的 ctx。
func (m *Manager) write(fn func(ctx context.Context, tx *store.Tx) error) error {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	return m.db.Write(ctx, func(tx *store.Tx) error { return fn(ctx, tx) })
}

// ---- 视图 ----

// Session 返回会话。
func (m *Manager) Session(ctx context.Context, id string) (apitypes.Session, error) {
	s, err := m.db.GetSession(ctx, id)
	if errors.Is(err, store.ErrNotFound) {
		return apitypes.Session{}, notFound("会话", id)
	}
	if err != nil {
		return apitypes.Session{}, err
	}
	counts, err := m.db.SessionCounts(ctx, id)
	if err != nil {
		return apitypes.Session{}, err
	}
	return sessionView(s, counts[id]), nil
}

// Turn 返回会话里的一个轮次。
func (m *Manager) Turn(ctx context.Context, sessionID, turnID string) (apitypes.Turn, error) {
	t, err := m.db.GetTurn(ctx, turnID)
	if errors.Is(err, store.ErrNotFound) || (err == nil && t.SessionID != sessionID) {
		if _, serr := m.Session(ctx, sessionID); serr != nil {
			return apitypes.Turn{}, serr
		}
		return apitypes.Turn{}, notFound("轮次", turnID)
	}
	if err != nil {
		return apitypes.Turn{}, err
	}
	return turnView(t), nil
}

// PendingPermissions 返回会话里等待审批的请求。
func (m *Manager) PendingPermissions(ctx context.Context, sessionID string) ([]apitypes.Permission, error) {
	rows, err := m.db.ListPermissions(ctx, store.PermissionQuery{SessionID: sessionID, Status: apitypes.PermissionPending})
	if err != nil {
		return nil, err
	}
	out := make([]apitypes.Permission, 0, len(rows))
	for _, p := range rows {
		out = append(out, permissionView(p))
	}
	return out, nil
}

// Detail 返回会话、最近 20 轮和等待审批的请求。
func (m *Manager) Detail(ctx context.Context, id string) (apitypes.SessionDetail, error) {
	s, err := m.Session(ctx, id)
	if err != nil {
		return apitypes.SessionDetail{}, err
	}
	rows, err := m.db.ListTurns(ctx, id, RecentTurns)
	if err != nil {
		return apitypes.SessionDetail{}, err
	}
	turns := make([]apitypes.Turn, 0, len(rows))
	for _, t := range rows {
		turns = append(turns, turnView(t))
	}
	perms, err := m.PendingPermissions(ctx, id)
	if err != nil {
		return apitypes.SessionDetail{}, err
	}
	return apitypes.SessionDetail{Session: s, Turns: turns, PendingPermissions: perms}, nil
}

// Result 返回会话、轮次和等待审批的请求（新建会话和追问的响应）。
func (m *Manager) Result(ctx context.Context, sessionID, turnID string) (apitypes.TurnResult, error) {
	s, err := m.Session(ctx, sessionID)
	if err != nil {
		return apitypes.TurnResult{}, err
	}
	t, err := m.Turn(ctx, sessionID, turnID)
	if err != nil {
		return apitypes.TurnResult{}, err
	}
	perms, err := m.PendingPermissions(ctx, sessionID)
	if err != nil {
		return apitypes.TurnResult{}, err
	}
	return apitypes.TurnResult{Session: s, Turn: t, PendingPermissions: perms}, nil
}

// ListQuery 是会话列表的筛选条件。
type ListQuery struct {
	Status    string
	Agent     string
	Workspace string
	Limit     int
	Cursor    string
}

// List 按 updated_at 倒序返回一页会话。
func (m *Manager) List(ctx context.Context, q ListQuery) (apitypes.SessionList, error) {
	ws := q.Workspace
	if ws != "" {
		// 库里存的是解析符号链接后的路径；解析不了（例如目录已删除）时按原样比较。
		if real, err := m.roots.Resolve(ws); err == nil {
			ws = real
		}
	}
	rows, next, err := m.db.ListSessions(ctx, store.SessionQuery{Status: q.Status, AgentID: q.Agent, Workspace: ws, Limit: q.Limit, Cursor: q.Cursor})
	if errors.Is(err, store.ErrBadCursor) {
		return apitypes.SessionList{}, problem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "cursor 无效")
	}
	if err != nil {
		return apitypes.SessionList{}, err
	}
	ids := make([]string, len(rows))
	for i, s := range rows {
		ids[i] = s.ID
	}
	counts, err := m.db.SessionCounts(ctx, ids...)
	if err != nil {
		return apitypes.SessionList{}, err
	}
	out := apitypes.SessionList{Sessions: make([]apitypes.Session, 0, len(rows)), NextCursor: apitypes.OptString(next)}
	for _, s := range rows {
		out.Sessions = append(out.Sessions, sessionView(s, counts[s.ID]))
	}
	return out, nil
}

// ---- 新建会话和追问 ----

// Created 是 Create 的结果；没有 prompt 时 TurnID 为空。
type Created struct {
	SessionID string
	TurnID    string
}

// Create 新建会话：校验请求，写库，然后在后台启动执行器进程；有 prompt 时同时排入第一轮。
func (m *Manager) Create(ctx context.Context, req apitypes.CreateSessionRequest) (Created, error) {
	if err := m.checkOpen(); err != nil {
		return Created{}, err
	}
	spec, ok := m.cat.Spec(req.Agent)
	if !ok {
		return Created{}, problem(http.StatusBadRequest, apitypes.CodeUnknownAgent, "未知的执行器 %q，可用的有：%s", req.Agent, strings.Join(m.cat.Registry().IDs(), "、"))
	}
	if err := m.checkAvailable(spec); err != nil {
		return Created{}, err
	}
	ws, err := m.roots.Resolve(req.Workspace)
	if err != nil {
		return Created{}, apitypes.WorkspaceProblem(err)
	}
	mode := req.Mode
	if mode == "" {
		mode = agents.TierReadOnly
	}
	if err := m.checkTier(spec, mode); err != nil {
		return Created{}, err
	}
	var prompt string
	if req.Prompt != nil {
		if prompt, err = m.checkPrompt(*req.Prompt); err != nil {
			return Created{}, err
		}
	}
	model, effort := deref(req.Model), deref(req.Effort)
	if err := m.checkOptions(ctx, spec, req.Model, req.Effort); err != nil {
		return Created{}, err
	}
	title := deref(req.Title)
	if req.Title == nil && prompt != "" {
		title = titleFrom(prompt)
	}
	now := store.Now()
	row := store.Session{
		ID: newID(sessionPrefix), AgentID: spec.ID, Workspace: ws, Mode: mode, Model: model, Effort: effort, Title: title,
		Status: apitypes.SessionStarting, CreatedAt: now, UpdatedAt: now,
	}
	var turn *store.Turn
	if prompt != "" {
		turn = &store.Turn{ID: newID(turnPrefix), SessionID: row.ID, Prompt: prompt, Status: apitypes.TurnQueued, CreatedAt: now}
	}
	l := m.newLive(row)
	l.mu.Lock()
	defer l.mu.Unlock()
	err = m.write(func(ctx context.Context, tx *store.Tx) error {
		if err := tx.InsertSession(ctx, row); err != nil {
			return err
		}
		if turn != nil {
			idx, err := tx.InsertTurn(ctx, *turn)
			turn.Index = idx
			return err
		}
		return nil
	})
	if err != nil {
		return Created{}, err
	}
	m.mu.Lock()
	m.sessions[row.ID] = l
	m.mu.Unlock()
	m.publish(row.ID, "", events.SessionCreated, l.viewLocked())
	out := Created{SessionID: row.ID}
	if turn != nil {
		out.TurnID = turn.ID
		l.queue = append(l.queue, turn.ID)
		m.publish(row.ID, turn.ID, events.TurnQueued, turnView(*turn))
	}
	l.startPending = true
	l.ensureWorkerLocked()
	m.log.Info("会话已创建", "session", row.ID, "agent", spec.ID, "mode", mode, "workspace", ws)
	return out, nil
}

// AddTurn 在会话里排入一个新轮次（追问）。会话为 detached 或 failed 时，轮次开始前先续接。
func (m *Manager) AddTurn(ctx context.Context, sessionID, prompt string) (string, error) {
	if err := m.checkOpen(); err != nil {
		return "", err
	}
	prompt, err := m.checkPrompt(prompt)
	if err != nil {
		return "", err
	}
	l, err := m.load(ctx, sessionID)
	if err != nil {
		return "", err
	}
	l.mu.Lock()
	row, live := l.row, l.proc != nil
	l.mu.Unlock()
	if row.Status == apitypes.SessionClosed || l.isClosing() {
		return "", problem(http.StatusConflict, apitypes.CodeSessionClosed, "会话已关闭")
	}
	if !live {
		// 需要启动新进程：执行器必须可用，已有 ACP 会话时还必须能续接。
		spec, ok := m.cat.Spec(row.AgentID)
		if !ok {
			return "", problem(http.StatusBadRequest, apitypes.CodeUnknownAgent, "执行器 %q 已不在注册表里", row.AgentID)
		}
		if err := m.checkLaunch(spec, row); err != nil {
			return "", err
		}
		if err := m.checkAvailable(spec); err != nil {
			return "", err
		}
		if row.ACPSessionID != "" {
			if err := m.checkResumable(ctx, l, spec); err != nil {
				return "", err
			}
		}
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.row.Status == apitypes.SessionClosed || l.closingFlag {
		return "", problem(http.StatusConflict, apitypes.CodeSessionClosed, "会话已关闭")
	}
	if len(l.queue) >= m.cfg.Limits.MaxQueuedTurns {
		return "", problem(http.StatusTooManyRequests, apitypes.CodeQueueFull, "会话里已有 %d 个轮次在排队（上限 max_queued_turns）", len(l.queue))
	}
	turn := store.Turn{ID: newID(turnPrefix), SessionID: sessionID, Prompt: prompt, Status: apitypes.TurnQueued, CreatedAt: store.Now()}
	if err := m.write(func(ctx context.Context, tx *store.Tx) error {
		idx, err := tx.InsertTurn(ctx, turn)
		turn.Index = idx
		return err
	}); err != nil {
		return "", err
	}
	l.queue = append(l.queue, turn.ID)
	m.publish(sessionID, turn.ID, events.TurnQueued, turnView(turn))
	l.stopIdleLocked()
	l.kick()
	l.ensureWorkerLocked()
	return turn.ID, nil
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

// titleFrom 取指令的第一个非空行作为标题，最多 80 个字符。
func titleFrom(prompt string) string {
	for line := range strings.SplitSeq(prompt, "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		if utf8.RuneCountInString(line) > TitleMaxRunes {
			line = string([]rune(line)[:TitleMaxRunes]) + "…"
		}
		return line
	}
	return ""
}

func (m *Manager) checkPrompt(p string) (string, error) {
	if strings.TrimSpace(p) == "" {
		return "", problem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "prompt 不能为空")
	}
	if int64(len(p)) > m.cfg.Limits.PromptMaxBytes {
		return "", problem(http.StatusBadRequest, apitypes.CodePromptTooLarge, "prompt 有 %d 字节，超过上限 %d（limits.prompt_max_bytes）", len(p), m.cfg.Limits.PromptMaxBytes)
	}
	return p, nil
}

func (m *Manager) checkAvailable(spec agents.Spec) error {
	av := m.cat.Check(spec)
	if av.Available {
		return nil
	}
	detail := fmt.Sprintf("执行器 %s 不可用：%s", spec.ID, av.Reason)
	if spec.InstallHint != "" {
		detail += "。安装提示：" + spec.InstallHint
	}
	return problem(http.StatusBadRequest, apitypes.CodeAgentUnavailable, "%s", detail)
}

// checkLaunch 也用于重启恢复。持久化的工作区已经是物理路径，不能跟随后来替换的链接切换工作区。
func (m *Manager) checkLaunch(spec agents.Spec, row store.Session) error {
	if err := m.checkTier(spec, row.Mode); err != nil {
		return err
	}
	ws, err := m.roots.Resolve(row.Workspace)
	if err != nil {
		return apitypes.WorkspaceProblem(err)
	}
	if ws != row.Workspace {
		return problem(http.StatusBadRequest, apitypes.CodeWorkspaceNotAllowed, "工作区的实际路径已改变")
	}
	return nil
}

func (m *Manager) checkTier(spec agents.Spec, tier string) error {
	if m.cat.SupportsTier(spec, tier) {
		return nil
	}
	allowed := strings.Join(m.cat.Tiers(spec), "、")
	if _, inRegistry := spec.Modes[tier]; inRegistry && tier == agents.TierFullAccess {
		return problem(http.StatusBadRequest, apitypes.CodeModeNotSupported,
			"full-access 没有开启（配置 policy.allow_full_access 为 false）；执行器 %s 可用的权限档：%s", spec.ID, allowed)
	}
	return problem(http.StatusBadRequest, apitypes.CodeModeNotSupported, "执行器 %s 不支持权限档 %s；可用的权限档：%s", spec.ID, tier, allowed)
}

// checkOptions 用探测到的配置项校验 model 和 effort。探测没有成功时跳过，等会话开始时由执行器判断。
// 执行器的模型列表会变：取值不在缓存的列表里，并且缓存早于 agents.ReprobeMinInterval 时，先重新探测一次再判定。
func (m *Manager) checkOptions(ctx context.Context, spec agents.Spec, model, effort *string) error {
	if model == nil && effort == nil {
		return nil
	}
	for _, v := range []*string{model, effort} {
		if v != nil && strings.TrimSpace(*v) == "" {
			return problem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "model 和 effort 不能是空字符串")
		}
	}
	info, err := m.cat.EnsureProbed(ctx, spec.ID)
	if err != nil {
		return err
	}
	if !info.OK() {
		return nil
	}
	err = optionsProblem(spec, info, model, effort)
	if err == nil {
		return nil
	}
	fresh, probed, perr := m.cat.RefreshIfStale(ctx, spec.ID)
	if perr != nil {
		if ctx.Err() == nil {
			m.log.Warn("重新探测执行器失败，按缓存的探测结果校验", "agent", spec.ID, "err", perr)
		}
		return err
	}
	if !probed {
		return err
	}
	m.log.Info("取值不在探测缓存里，已重新探测", "agent", spec.ID, "model", deref(model), "effort", deref(effort))
	if !fresh.OK() {
		return nil
	}
	return optionsProblem(spec, fresh, model, effort)
}

// optionsProblem 检查 model 和 effort 在不在探测结果的可选值里，不在时返回 400 问题。
func optionsProblem(spec agents.Spec, info *agents.ProbeInfo, model, effort *string) error {
	check := func(name, category string, value *string) error {
		if value == nil {
			return nil
		}
		opt, ok := acpclient.FindCategory(info.ConfigOptions, category)
		if !ok {
			return problem(http.StatusBadRequest, apitypes.CodeOptionUnsupported, "执行器 %s 不支持设置 %s（没有 category 为 %s 的配置项）", spec.ID, name, category)
		}
		allowed := opt.Values()
		if !slices.Contains(allowed, *value) {
			return problem(http.StatusBadRequest, apitypes.CodeInvalidOptionValue, "%s 的取值 %q 无效，允许的取值：%s", name, *value, strings.Join(allowed, "、"))
		}
		return nil
	}
	if err := check("model", acpclient.CategoryModel, model); err != nil {
		return err
	}
	return check("effort", acpclient.CategoryThoughtLevel, effort)
}

// checkResumable 检查 detached 会话能否续接：执行器要支持 resume 或 load（能力来自这个会话上次的进程，或探测结果）。
func (m *Manager) checkResumable(ctx context.Context, l *live, spec agents.Spec) error {
	l.mu.Lock()
	caps := l.caps
	l.mu.Unlock()
	if caps == nil {
		info, err := m.cat.EnsureProbed(ctx, spec.ID)
		if err != nil {
			return err
		}
		if info.OK() {
			caps = info.Capabilities
		}
	}
	if caps != nil && !caps.ResumeSession && !caps.LoadSession {
		return problem(http.StatusConflict, apitypes.CodeResumeUnsupported, "执行器 %s 既不支持 session/resume 也不支持 session/load，会话的进程已经结束，无法追问", spec.ID)
	}
	return nil
}

// ---- 修改、取消、审批、关闭 ----

// Patch 修改会话的 model、effort、权限档和标题。有轮次在运行（或正在启动）时返回 409 session_busy；
// 有进程时立即应用到执行器；没有进程时先保存，下次续接时生效。
func (m *Manager) Patch(ctx context.Context, id string, req apitypes.PatchSessionRequest) (apitypes.Session, error) {
	if err := m.checkOpen(); err != nil {
		return apitypes.Session{}, err
	}
	l, err := m.load(ctx, id)
	if err != nil {
		return apitypes.Session{}, err
	}
	l.mu.Lock()
	row := l.row
	l.mu.Unlock()
	if row.Status == apitypes.SessionClosed {
		return apitypes.Session{}, problem(http.StatusConflict, apitypes.CodeSessionClosed, "会话已关闭")
	}
	spec, ok := m.cat.Spec(row.AgentID)
	if !ok && (req.Mode != nil || req.Model != nil || req.Effort != nil) {
		return apitypes.Session{}, problem(http.StatusBadRequest, apitypes.CodeUnknownAgent, "执行器 %q 已不在注册表里", row.AgentID)
	}
	if req.Mode != nil {
		if err := m.checkTier(spec, *req.Mode); err != nil {
			return apitypes.Session{}, err
		}
	}
	if err := m.checkOptions(ctx, spec, req.Model, req.Effort); err != nil {
		return apitypes.Session{}, err
	}
	// opMu 保证应用配置时没有轮次开始；拿不到说明正在启动或运行轮次。
	if !l.opMu.TryLock() {
		return apitypes.Session{}, problem(http.StatusConflict, apitypes.CodeSessionBusy, "会话有轮次在运行，稍后再改")
	}
	defer l.opMu.Unlock()
	l.mu.Lock()
	cur := l.row
	if cur.Status == apitypes.SessionClosed || l.closingFlag {
		l.mu.Unlock()
		return apitypes.Session{}, problem(http.StatusConflict, apitypes.CodeSessionClosed, "会话已关闭")
	}
	if l.running != nil || cur.Status == apitypes.SessionBusy || cur.Status == apitypes.SessionStarting {
		l.mu.Unlock()
		return apitypes.Session{}, problem(http.StatusConflict, apitypes.CodeSessionBusy, "会话有轮次在运行，稍后再改")
	}
	next := cur
	if req.Mode != nil {
		next.Mode = *req.Mode
	}
	if req.Model != nil {
		next.Model = *req.Model
	}
	if req.Effort != nil {
		next.Effort = *req.Effort
	}
	if req.Title != nil {
		next.Title = strings.TrimSpace(*req.Title)
	}
	ap := l.proc
	agentChanged := next.Mode != cur.Mode || next.Model != cur.Model || next.Effort != cur.Effort
	var undo []configSetting
	if ap != nil && agentChanged {
		l.patching = true
		l.stopIdleLocked()
		l.mu.Unlock()
		defer func() {
			l.mu.Lock()
			l.patching = false
			l.armIdleLocked()
			l.mu.Unlock()
		}()
		undo, err = ap.applyConfig(m.stopCtx, spec, applyChanges{
			mode: next.Mode != cur.Mode, model: next.Model != cur.Model, effort: next.Effort != cur.Effort,
		}, next)
		if err != nil {
			l.rollback(ap, undo)
			return apitypes.Session{}, problem(http.StatusBadRequest, apitypes.CodeInvalidOptionValue, "执行器拒绝了新的设置：%v", err)
		}
		l.mu.Lock()
	}
	// ACP 调用期间进程可能退出，保留 watch 最新写入的状态。
	updated := l.row
	updated.Mode, updated.Model, updated.Effort, updated.Title = next.Mode, next.Model, next.Effort, next.Title
	updated.UpdatedAt = store.Now()
	if err := m.write(func(ctx context.Context, tx *store.Tx) error { return tx.UpdateSession(ctx, updated) }); err != nil {
		l.mu.Unlock()
		l.rollback(ap, undo)
		return apitypes.Session{}, err
	}
	l.row = updated
	view := l.viewLocked()
	m.publish(id, "", events.SessionStatus, view)
	l.mu.Unlock()
	return view, nil
}

// Cancel 取消轮次：turnID 为空时取消运行中和排队中的全部轮次。排队中的轮次直接变为 canceled；
// 运行中的轮次走取消流程（session/cancel，5 秒后 SIGTERM，再 5 秒后 SIGKILL），等它结束后返回。
// 返回最终状态为 canceled 的轮次。
func (m *Manager) Cancel(ctx context.Context, sessionID, turnID string) ([]string, error) {
	l, err := m.load(ctx, sessionID)
	if err != nil {
		return nil, err
	}
	if turnID != "" {
		if _, err := m.Turn(ctx, sessionID, turnID); err != nil {
			return nil, err
		}
	}
	l.mu.Lock()
	canceled := l.cancelQueuedLocked(turnID)
	rt := l.running
	if rt != nil && (turnID == "" || rt.id == turnID) {
		l.cancelRunningLocked(rt, false, nil)
	} else {
		rt = nil
	}
	l.mu.Unlock()
	l.kick()
	if rt != nil {
		select {
		case <-rt.done:
		case <-ctx.Done():
			return canceled, ctx.Err()
		}
		t, err := m.db.GetTurn(ctx, rt.id)
		if err != nil {
			return nil, err
		}
		if t.Status == apitypes.TurnCanceled {
			canceled = append(canceled, rt.id)
		}
	}
	if canceled == nil {
		canceled = []string{}
	}
	return canceled, nil
}

// Decide 提交用户对一个审批请求的选择（可以是执行器给出的任一选项）。
func (m *Manager) Decide(ctx context.Context, sessionID, permissionID, optionID string) (apitypes.Permission, error) {
	p, err := m.db.GetPermission(ctx, permissionID)
	if errors.Is(err, store.ErrNotFound) || (err == nil && p.SessionID != sessionID) {
		if _, serr := m.Session(ctx, sessionID); serr != nil {
			return apitypes.Permission{}, serr
		}
		return apitypes.Permission{}, notFound("审批请求", permissionID)
	}
	if err != nil {
		return apitypes.Permission{}, err
	}
	notPending := problem(http.StatusConflict, apitypes.CodePermissionNotPending, "审批请求已经是 %s，不能再选择", p.Status)
	if p.Status != apitypes.PermissionPending {
		return apitypes.Permission{}, notPending
	}
	m.mu.Lock()
	l := m.sessions[sessionID]
	m.mu.Unlock()
	if l == nil {
		return apitypes.Permission{}, notPending
	}
	l.mu.Lock()
	pp := l.pending[permissionID]
	if pp == nil {
		l.mu.Unlock()
		cur, err := m.db.GetPermission(ctx, permissionID)
		if err == nil {
			return apitypes.Permission{}, problem(http.StatusConflict, apitypes.CodePermissionNotPending, "审批请求已经是 %s，不能再选择", cur.Status)
		}
		return apitypes.Permission{}, notPending
	}
	var ids []string
	found := false
	for _, o := range pp.options {
		ids = append(ids, o.ID)
		found = found || o.ID == optionID
	}
	if !found {
		l.mu.Unlock()
		return apitypes.Permission{}, problem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "optionId %q 不是这个审批请求的选项，可选：%s", optionID, strings.Join(ids, "、"))
	}
	row, err := l.resolvePendingLocked(pp, apitypes.PermissionResolved, apitypes.DecidedByUser, optionID, acpclient.PermissionOutcome{OptionID: optionID})
	l.mu.Unlock()
	if err != nil {
		return apitypes.Permission{}, err
	}
	return permissionView(row), nil
}

type closeCall struct {
	done chan struct{}
	view apitypes.Session
	err  error
}

// Close 只让请求的 ctx 控制等待。关闭一旦开始就由管理器负责完成，重复关闭和删除共享结果。
func (m *Manager) Close(ctx context.Context, id string) (apitypes.Session, error) {
	l, err := m.load(ctx, id)
	if err != nil {
		return apitypes.Session{}, err
	}
	l.mu.Lock()
	if l.row.Status == apitypes.SessionClosed {
		v := l.viewLocked()
		l.mu.Unlock()
		return v, nil
	}
	call := l.closeCall
	if call == nil {
		if err := m.checkOpen(); err != nil {
			l.mu.Unlock()
			return apitypes.Session{}, err
		}
		call = &closeCall{done: make(chan struct{})}
		l.closeCall = call
		l.closingFlag = true
		l.stopIdleLocked()
		if l.startCancel != nil {
			l.startCancel()
		}
		m.wg.Go(func() { l.finishClose(call) })
	}
	l.mu.Unlock()
	select {
	case <-call.done:
		return call.view, call.err
	case <-ctx.Done():
		return apitypes.Session{}, ctx.Err()
	}
}

func (l *live) finishClose(call *closeCall) {
	defer close(call.done)
	l.mu.Lock()
	l.cancelQueuedLocked("")
	if rt := l.running; rt != nil {
		l.cancelRunningLocked(rt, false, nil)
	}
	l.mu.Unlock()
	l.kick()
	// opMu 等待启动、轮次或配置修改结束，closingFlag 阻止新操作。
	l.opMu.Lock()
	l.mu.Lock()
	ap := l.proc
	l.proc = nil
	l.mu.Unlock()
	l.opMu.Unlock()
	if ap != nil {
		l.closeProcess(l.m.stopCtx, ap)
	}
	l.reclaiming.Wait()
	l.mu.Lock()
	defer l.mu.Unlock()
	next := l.row
	next.Status, next.ClosedAt = apitypes.SessionClosed, store.Now()
	next.UpdatedAt = next.ClosedAt
	call.err = l.m.write(func(ctx context.Context, tx *store.Tx) error { return tx.UpdateSession(ctx, next) })
	if call.err != nil {
		l.closeCall = nil // 保持禁止新轮次，允许下一次 Close 重试写库。
		l.m.log.Error("保存关闭状态失败", "session", l.id, "err", call.err)
		return
	}
	l.row = next
	call.view = l.viewLocked()
	l.m.publish(l.id, "", events.SessionStatus, call.view)
	l.m.log.Info("会话已关闭", "session", l.id)
}

// Delete 删除会话：先按 Close 关闭（取消轮次、结束执行器进程），等空闲回收中的进程也结束，再删除会话的轮次、
// 事件、审批记录和执行器的 stderr 日志。返回删除前的会话；之后再访问返回 404，订阅它的事件流随之结束。
func (m *Manager) Delete(ctx context.Context, id string) (apitypes.Session, error) {
	if err := m.checkOpen(); err != nil {
		return apitypes.Session{}, err
	}
	v, err := m.Close(ctx, id)
	if err != nil {
		return apitypes.Session{}, err
	}
	if err := ctx.Err(); err != nil {
		return apitypes.Session{}, err
	}

	m.deletedMu.Lock()
	_, dup := m.deleted[id]
	m.deleted[id] = struct{}{}
	m.deletedMu.Unlock()
	if dup {
		return apitypes.Session{}, notFound("会话", id)
	}
	m.mu.Lock()
	delete(m.sessions, id)
	m.mu.Unlock()
	// 从这里开始不管请求是否取消，都要删完或者撤销登记。关闭过程发布的事件可能还在事件总线里，先写进库再一起删除。
	fctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
	if err := m.bus.Flush(fctx); err != nil && !errors.Is(err, events.ErrClosed) {
		m.log.Warn("删除会话前写入事件失败", "session", id, "err", err)
	}
	cancel()
	err = m.write(func(ctx context.Context, tx *store.Tx) error { return tx.DeleteSession(ctx, id) })
	if errors.Is(err, store.ErrNotFound) {
		return apitypes.Session{}, notFound("会话", id)
	}
	if err != nil {
		m.deletedMu.Lock()
		delete(m.deleted, id)
		m.deletedMu.Unlock()
		return apitypes.Session{}, err
	}
	m.bus.DropSession(id)
	if path, err := m.paths.SessionStderrLog(id); err == nil {
		if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
			m.log.Warn("删除执行器 stderr 日志失败", "session", id, "err", err)
		}
	}
	m.log.Info("会话已删除", "session", id)
	return v, nil
}

// ---- 等待 ----

// WaitTurn 等轮次结束或进入 awaiting_approval，最多等 d。返回是否等到了。
func (m *Manager) WaitTurn(ctx context.Context, sessionID, turnID string, d time.Duration) (bool, error) {
	return m.waitFor(ctx, events.Filter{SessionID: sessionID, TurnID: turnID}, d, func(ctx context.Context) (bool, error) {
		t, err := m.db.GetTurn(ctx, turnID)
		if errors.Is(err, store.ErrNotFound) {
			return false, notFound("会话", sessionID) // 等待期间会话被删除
		}
		if err != nil {
			return false, err
		}
		return finished(t.Status) || t.Status == apitypes.TurnAwaitingApproval, nil
	})
}

// WaitSettled 等会话离开 starting（进程启动并握手完成，或失败），最多等 d。
func (m *Manager) WaitSettled(ctx context.Context, sessionID string, d time.Duration) (bool, error) {
	return m.waitFor(ctx, events.Filter{SessionID: sessionID}, d, func(ctx context.Context) (bool, error) {
		s, err := m.db.GetSession(ctx, sessionID)
		if errors.Is(err, store.ErrNotFound) {
			return false, notFound("会话", sessionID) // 等待期间会话被删除
		}
		if err != nil {
			return false, err
		}
		return s.Status != apitypes.SessionStarting, nil
	})
}

// waitFor 在相关事件到达时（以及每隔一段时间）检查 done，直到它返回 true、等满 d 或 ctx 结束。
func (m *Manager) waitFor(ctx context.Context, f events.Filter, d time.Duration, done func(context.Context) (bool, error)) (bool, error) {
	if d <= 0 {
		return done(ctx)
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	poll := time.NewTicker(500 * time.Millisecond)
	defer poll.Stop()
	for {
		sub := m.bus.Subscribe(f)
		ok, err := done(ctx)
		if err != nil || ok {
			sub.Close()
			return ok, err
		}
		resubscribe := false
		for !resubscribe {
			select {
			case _, open := <-sub.Events():
				if !open {
					resubscribe = true
					if errors.Is(sub.Err(), events.ErrClosed) {
						sub.Close()
						return done(ctx)
					}
					continue
				}
			case <-poll.C:
			case <-timer.C:
				sub.Close()
				return done(ctx)
			case <-ctx.Done():
				sub.Close()
				return false, ctx.Err()
			}
			ok, err := done(ctx)
			if err != nil || ok {
				sub.Close()
				return ok, err
			}
		}
		sub.Close()
	}
}

// ---- 载入、恢复、退出 ----

// load 返回会话的内存对象，第一次用到时从库里载入。
func (m *Manager) load(ctx context.Context, id string) (*live, error) {
	m.mu.Lock()
	l := m.sessions[id]
	m.mu.Unlock()
	if l != nil {
		return l, nil
	}
	row, err := m.db.GetSession(ctx, id)
	if errors.Is(err, store.ErrNotFound) {
		return nil, notFound("会话", id)
	}
	if err != nil {
		return nil, err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if l := m.sessions[id]; l != nil {
		return l, nil
	}
	// 读库之后、拿到锁之前会话可能刚被删除：不能用读到的旧行重新载入。
	m.deletedMu.RLock()
	_, gone := m.deleted[id]
	m.deletedMu.RUnlock()
	if gone {
		return nil, notFound("会话", id)
	}
	l = m.newLive(row)
	m.sessions[id] = l
	return l, nil
}

// Recover 修复上次运行留下的状态（执行计划 §10「服务启动时的恢复」），然后把排队的轮次按原顺序重新入队：
//   - running 和 awaiting_approval 的轮次 → interrupted；
//   - pending 的审批 → expired，decided_by 为 shutdown；
//   - starting、ready、busy 的会话 → detached。
//
// 残留进程由 app 在打开数据库后清理。
func (m *Manager) Recover(ctx context.Context) error {
	turns, err := m.db.ListTurnsByStatus(ctx, apitypes.TurnRunning, apitypes.TurnAwaitingApproval)
	if err != nil {
		return err
	}
	perms, err := m.db.ListPermissions(ctx, store.PermissionQuery{Status: apitypes.PermissionPending})
	if err != nil {
		return err
	}
	sessions, err := m.db.ListSessionsByStatus(ctx, apitypes.SessionStarting, apitypes.SessionReady, apitypes.SessionBusy)
	if err != nil {
		return err
	}
	now := store.Now()
	err = m.write(func(ctx context.Context, tx *store.Tx) error {
		if _, err := tx.SetTurnStatus(ctx, apitypes.TurnInterrupted, now, apitypes.TurnRunning, apitypes.TurnAwaitingApproval); err != nil {
			return err
		}
		if _, err := tx.ExpirePendingPermissions(ctx, apitypes.DecidedByShutdown, now); err != nil {
			return err
		}
		_, err := tx.SetSessionStatus(ctx, apitypes.SessionDetached, now, apitypes.SessionStarting, apitypes.SessionReady, apitypes.SessionBusy)
		return err
	})
	if err != nil {
		return err
	}
	for _, p := range perms {
		if row, err := m.db.GetPermission(ctx, p.ID); err == nil {
			m.publish(row.SessionID, row.TurnID, events.PermissionResolved, permissionView(row))
		}
	}
	for _, t := range turns {
		if row, err := m.db.GetTurn(ctx, t.ID); err == nil {
			m.publish(row.SessionID, row.ID, events.TurnFinished, turnView(row))
		}
	}
	for _, s := range sessions {
		if v, err := m.Session(ctx, s.ID); err == nil {
			m.publish(s.ID, "", events.SessionStatus, v)
		}
	}
	if n := len(turns) + len(perms) + len(sessions); n > 0 {
		m.log.Warn("已恢复上次退出时的状态", "interrupted_turns", len(turns), "expired_permissions", len(perms), "detached_sessions", len(sessions))
	}
	queued, err := m.db.ListTurnsByStatus(ctx, apitypes.TurnQueued)
	if err != nil {
		return err
	}
	bySession := map[string][]string{}
	var order []string
	for _, t := range queued {
		if _, ok := bySession[t.SessionID]; !ok {
			order = append(order, t.SessionID)
		}
		bySession[t.SessionID] = append(bySession[t.SessionID], t.ID)
	}
	for _, id := range order {
		l, err := m.load(ctx, id)
		if err != nil {
			return err
		}
		l.mu.Lock()
		if l.row.Status == apitypes.SessionClosed {
			l.queue = bySession[id]
			l.cancelQueuedLocked("")
		} else {
			l.queue = append(l.queue, bySession[id]...)
			l.ensureWorkerLocked()
		}
		l.mu.Unlock()
	}
	if len(queued) > 0 {
		m.log.Info("排队的轮次已重新入队", "turns", len(queued), "sessions", len(order))
	}
	return nil
}

// Shutdown 优雅退出（执行计划 §10）：不再接受新的请求和轮次；运行中的轮次走取消流程，最终状态记为 interrupted；
// pending 的审批记为 expired；关闭全部执行器进程；排队中的轮次保留，下次启动时重新入队。
func (m *Manager) Shutdown(ctx context.Context) {
	if !m.closing.CompareAndSwap(false, true) {
		return
	}
	close(m.stop)
	m.cancel()
	m.mu.Lock()
	lives := make([]*live, 0, len(m.sessions))
	for _, l := range m.sessions {
		lives = append(lives, l)
	}
	m.mu.Unlock()
	var wg sync.WaitGroup
	for _, l := range lives {
		wg.Go(func() { l.shutdown(ctx) })
	}
	waitGroup(ctx, &wg)
	waitGroup(ctx, &m.wg)
	m.cat.Close(ctx)
}

func waitGroup(ctx context.Context, wg *sync.WaitGroup) {
	done := make(chan struct{})
	go func() {
		wg.Wait()
		close(done)
	}()
	select {
	case <-done:
	case <-ctx.Done():
	}
}

// acquireLiveSlot 没有名额时尝试回收一个空闲进程。回收在后台完成，必须等到真正退出。
func (l *live) acquireLiveSlot() bool {
	m := l.m
	select {
	case m.admitting <- struct{}{}:
		defer func() { <-m.admitting }()
	case <-l.kickc:
		return false
	case <-m.stop:
		return false
	}
	for {
		select {
		case m.liveSlots <- struct{}{}:
			return true
		default:
		}
		idle := m.idleReady
		if m.reclaimOldest() {
			idle = nil
		}
		select {
		case m.liveSlots <- struct{}{}:
			return true
		case <-idle:
		case <-l.kickc:
			return false
		case <-m.stop:
			return false
		}
	}
}

func (m *Manager) notifyIdle() {
	select {
	case m.idleReady <- struct{}{}:
	default:
	}
}

func (m *Manager) reclaimOldest() bool {
	m.mu.Lock()
	lives := make([]*live, 0, len(m.sessions))
	for _, l := range m.sessions {
		lives = append(lives, l)
	}
	m.mu.Unlock()
	type candidate struct {
		l    *live
		last time.Time
	}
	var idle []candidate
	for _, l := range lives {
		l.mu.Lock()
		if l.idleLocked() {
			idle = append(idle, candidate{l, l.lastUsed})
		}
		l.mu.Unlock()
	}
	slices.SortFunc(idle, func(a, b candidate) int { return a.last.Compare(b.last) })
	for _, c := range idle {
		if c.l.reclaim("在线进程达到 max_live_sessions") {
			return true
		}
	}
	return false
}
