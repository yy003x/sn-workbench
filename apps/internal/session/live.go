//go:build unix

package session

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"

	"sn-workbench/apps/internal/acpclient"
	"sn-workbench/apps/internal/agents"
	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
	"sn-workbench/apps/internal/policy"
	"sn-workbench/apps/internal/store"
	"sn-workbench/apps/internal/supervisor"
)

// live 是一个会话在内存里的状态。字段由 mu 保护；opMu 在启动进程、执行轮次和应用 PATCH 时持有，
// 保证这三件事不会同时进行。持有 mu 时不调用执行器（ACP 请求可能很慢，而且 update 回调也要拿 mu）。
type live struct {
	m  *Manager
	id string

	opMu sync.Mutex

	mu           sync.Mutex
	row          store.Session
	queue        []string // 排队中的轮次，按顺序
	worker       bool
	startPending bool // 新建会话时立即启动进程
	closingFlag  bool // 正在关闭（DELETE）
	closeCall    *closeCall
	patching     bool // 应用配置期间不能回收进程
	proc         *agentProc
	caps         *acpclient.Capabilities // 最近一次 initialize 的能力
	running      *runningTurn
	startCancel  context.CancelFunc // 正在启动进程时，结束握手（DELETE 用）
	pending      map[string]*pendingPermission
	lastUsed     time.Time
	idle         *time.Timer
	kickc        chan struct{}
	stderr       stderrLimiter

	// reclaiming 是空闲回收时在后台结束执行器进程的协程；删除会话前等它们结束。Add 在持有 mu 时调用。
	reclaiming sync.WaitGroup
}

// agentProc 是一个执行器进程和它的 ACP 连接。
type agentProc struct {
	proc          *supervisor.Process
	conn          *acpclient.Conn
	caps          acpclient.Capabilities
	acpID         string
	modeID        string
	configOptions []acpclient.ConfigOption
}

// runningTurn 是正在执行的轮次。
type runningTurn struct {
	id     string
	prompt string
	proc   *agentProc
	text   strings.Builder // 消息片段拼接成的结果文本
	done   chan struct{}   // 轮次写库、发完 turn.finished 后关闭

	cancelRequested bool // 服务发起了取消（session/cancel）
	interrupt       bool // 服务退出：最终状态记为 interrupted
	rejected        bool // 这一轮有审批被拒绝（策略、用户或超时）
}

// pendingPermission 是等待用户决定的审批请求。
type pendingPermission struct {
	id      string
	turnID  string
	options []acpclient.PermissionOption
	reply   chan acpclient.PermissionOutcome
	timer   *time.Timer
}

func (m *Manager) newLive(row store.Session) *live {
	return &live{m: m, id: row.ID, row: row, pending: map[string]*pendingPermission{}, kickc: make(chan struct{}, 1), lastUsed: time.Now()}
}

func (l *live) isClosing() bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.closingFlag
}

// kick 唤醒等待名额的工作协程，让它重新检查队列。
func (l *live) kick() {
	select {
	case l.kickc <- struct{}{}:
	default:
	}
}

// ---- 视图、写库、状态 ----

// viewLocked 返回会话的 API 结构（读库统计轮次数和待审批数）。
func (l *live) viewLocked() apitypes.Session {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	counts, err := l.m.db.SessionCounts(ctx, l.id)
	if err != nil {
		l.m.log.Warn("统计会话失败", "session", l.id, "err", err)
	}
	return sessionView(l.row, counts[l.id])
}

func (l *live) saveLocked() error {
	row := l.row
	return l.m.write(func(ctx context.Context, tx *store.Tx) error { return tx.UpdateSession(ctx, row) })
}

// setStatusLocked 改变会话状态，写库并发 session.status 事件。errInfo 不为 nil 时记为 last_error；
// 变为 ready 时清空 last_error。turnID 是引起这次变化的轮次（可以为空）。
func (l *live) setStatusLocked(status string, errInfo *apitypes.ErrorInfo, turnID string) {
	changed := l.row.Status != status
	l.row.Status = status
	if errInfo != nil {
		l.row.LastError = errorJSON(errInfo.Code, errInfo.Message)
		changed = true
	} else if status == apitypes.SessionReady && l.row.LastError != "" {
		l.row.LastError = ""
		changed = true
	}
	if !changed {
		return
	}
	l.row.UpdatedAt = store.Now()
	if err := l.saveLocked(); err != nil {
		l.m.log.Error("保存会话状态失败", "session", l.id, "status", status, "err", err)
	}
	l.m.publish(l.id, turnID, events.SessionStatus, l.viewLocked())
}

// finishTurnLocked 把轮次写成最终状态并发 turn.finished。
func (l *live) finishTurnLocked(t store.Turn) {
	if t.FinishedAt.IsZero() {
		t.FinishedAt = store.Now()
	}
	if err := l.m.write(func(ctx context.Context, tx *store.Tx) error { return tx.UpdateTurn(ctx, t) }); err != nil {
		l.m.log.Error("保存轮次失败", "session", l.id, "turn", t.ID, "err", err)
		return
	}
	l.m.publish(l.id, t.ID, events.TurnFinished, turnView(t))
}

// cancelQueuedLocked 取消排队中的轮次（turnID 为空时全部取消），返回被取消的轮次。不接触执行器。
func (l *live) cancelQueuedLocked(turnID string) []string {
	var canceled []string
	keep := l.queue[:0]
	for _, id := range l.queue {
		if turnID != "" && id != turnID {
			keep = append(keep, id)
			continue
		}
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		t, err := l.m.db.GetTurn(ctx, id)
		cancel()
		if err != nil {
			l.m.log.Error("读取排队的轮次失败", "turn", id, "err", err)
			continue
		}
		t.Status = apitypes.TurnCanceled
		l.finishTurnLocked(t)
		canceled = append(canceled, id)
	}
	l.queue = keep
	return canceled
}

// ---- 工作协程 ----

func (l *live) ensureWorkerLocked() {
	if l.worker || l.m.closing.Load() {
		return
	}
	l.worker = true
	l.m.wg.Add(1)
	go l.run()
}

// run 是会话的工作协程：需要时启动（或续接）执行器进程，然后按顺序执行排队的轮次，队列空了就退出。
func (l *live) run() {
	defer l.m.wg.Done()
	starts := 0 // 上一个轮次之后启动进程的次数
	for {
		l.mu.Lock()
		if l.m.closing.Load() || l.closingFlag {
			l.worker = false
			l.mu.Unlock()
			return
		}
		needStart := l.proc == nil && (l.startPending || len(l.queue) > 0)
		if !needStart && len(l.queue) == 0 {
			l.worker = false
			l.armIdleLocked()
			l.mu.Unlock()
			return
		}
		l.mu.Unlock()
		if needStart {
			if !l.acquireLiveSlot() {
				continue
			}
			l.opMu.Lock()
			l.mu.Lock()
			if l.closingFlag || l.m.closing.Load() || l.proc != nil || (!l.startPending && len(l.queue) == 0) {
				l.mu.Unlock()
				<-l.m.liveSlots
			} else if starts >= 2 {
				// 进程握手成功后、轮次开始前就退出了两次：不再重试，排队的轮次失败。
				firstTurn := l.queue[0]
				l.mu.Unlock()
				<-l.m.liveSlots
				l.failStart(nil, apitypes.ErrAgentCrashed, "执行器进程启动后立即退出", firstTurn)
				starts = 0
			} else {
				starts++
				l.startLocked()
			}
			l.opMu.Unlock()
			continue
		}
		if !l.acquireSlot() {
			continue
		}
		l.opMu.Lock()
		l.mu.Lock()
		if len(l.queue) == 0 || l.proc == nil || l.closingFlag || l.m.closing.Load() {
			l.mu.Unlock()
			l.opMu.Unlock()
			l.m.releaseSlot()
			continue
		}
		rt := &runningTurn{id: l.queue[0], proc: l.proc, done: make(chan struct{})}
		l.queue = l.queue[1:]
		l.running = rt
		l.stopIdleLocked()
		l.mu.Unlock()
		l.runTurn(rt)
		l.opMu.Unlock()
		l.m.releaseSlot()
		starts = 0
	}
}

// acquireSlot 等全局的运行名额；队列变化或开始退出时返回 false，由调用方重新检查。
func (l *live) acquireSlot() bool {
	select {
	case l.m.slots <- struct{}{}:
		return true
	case <-l.kickc:
		return false
	case <-l.m.stop:
		return false
	}
}

func (m *Manager) releaseSlot() { <-m.slots }

// ---- 启动和续接 ----

// startLocked 在 opMu 和 mu 下接手在线名额，登记启动后释放 mu。启动失败时释放名额，
// 成功时由负责结束进程的一方在清理进程记录时释放。
func (l *live) startLocked() {
	m := l.m
	sctx, scancel := context.WithCancel(m.stopCtx)
	defer scancel()
	l.startPending = false
	row := l.row
	firstTurn := ""
	if len(l.queue) > 0 {
		firstTurn = l.queue[0]
	}
	l.startCancel = scancel
	l.stopIdleLocked()
	l.setStatusLocked(apitypes.SessionStarting, nil, firstTurn)
	l.mu.Unlock()
	defer func() {
		l.mu.Lock()
		l.startCancel = nil
		l.mu.Unlock()
	}()

	spec, ok := m.cat.Spec(row.AgentID)
	if !ok {
		<-m.liveSlots
		l.failStart(nil, apitypes.ErrAgentStartFailed, fmt.Sprintf("执行器 %q 不在注册表里", row.AgentID), firstTurn)
		return
	}
	if err := m.checkLaunch(spec, row); err != nil {
		<-m.liveSlots
		code := apitypes.ErrAgentStartFailed
		if p, ok := err.(*apitypes.Problem); ok {
			code = p.Code
		}
		l.failStart(nil, code, err.Error(), firstTurn)
		return
	}
	stderrLog, err := m.paths.SessionStderrLog(l.id)
	if err != nil {
		stderrLog = ""
	}
	proc, err := m.cat.Launch(spec, agents.LaunchSpec{Dir: row.Workspace, StderrLog: stderrLog, OnStderr: l.onStderr})
	if err != nil {
		<-m.liveSlots
		l.failStart(nil, apitypes.ErrAgentStartFailed, "启动执行器失败："+err.Error(), firstTurn)
		return
	}
	rec := proc.Record()
	if err := m.write(func(ctx context.Context, tx *store.Tx) error {
		return tx.UpsertProcess(ctx, store.Process{SessionID: l.id, PID: rec.PID, PGID: rec.PGID, StartedAt: rec.StartedAt, Command: rec.Command})
	}); err != nil {
		m.log.Error("记录执行器进程失败", "session", l.id, "err", err)
	}
	ap := &agentProc{proc: proc}
	ap.conn = acpclient.New(proc.Stdin, proc.Stdout, acpclient.Options{
		Handler:       &handler{l: l, ap: ap},
		ClientVersion: m.version,
		Logger:        m.log.With("session", l.id, "agent", spec.ID),
	})
	m.log.Info("执行器进程已启动", "session", l.id, "agent", spec.ID, "pid", rec.PID)

	ctx, cancel := context.WithTimeout(sctx, HandshakeTimeout)
	init, err := ap.conn.Initialize(ctx)
	cancel()
	if err != nil {
		l.failStart(ap, apitypes.ErrAgentStartFailed, l.describe(ap, "initialize 失败", err), firstTurn)
		return
	}
	ap.caps = init.Capabilities
	caps := init.Capabilities
	l.mu.Lock()
	l.caps = &caps
	l.mu.Unlock()

	var setup *acpclient.SessionSetup
	ctx, cancel = context.WithTimeout(sctx, HandshakeTimeout)
	switch {
	case row.ACPSessionID == "":
		setup, err = ap.conn.NewSession(ctx, row.Workspace, spec.SessionMeta)
	case caps.ResumeSession:
		setup, err = ap.conn.ResumeSession(ctx, row.ACPSessionID, row.Workspace, spec.SessionMeta)
	case caps.LoadSession:
		setup, err = ap.conn.LoadSession(ctx, row.ACPSessionID, row.Workspace, spec.SessionMeta)
	default:
		cancel()
		l.failStart(ap, apitypes.ErrResumeUnsupported, fmt.Sprintf("执行器 %s 既不支持 session/resume 也不支持 session/load，无法续接", spec.ID), firstTurn)
		return
	}
	cancel()
	if err != nil {
		if acpclient.IsAuthRequired(err) {
			l.failStart(ap, apitypes.ErrAgentAuthRequired, fmt.Sprintf("执行器 %s 需要先登录：请先在终端里登录该工具，然后重试。（%v）", spec.ID, err), firstTurn)
			return
		}
		l.failStart(ap, apitypes.ErrAgentStartFailed, l.describe(ap, "建立 ACP 会话失败", err), firstTurn)
		return
	}
	ap.acpID = setup.SessionID
	if setup.Modes != nil {
		ap.modeID = setup.Modes.CurrentModeID
	}
	ap.configOptions = setup.ConfigOptions
	if row.ACPSessionID == "" {
		// 新会话的配置项和探测缓存不一致时（执行器的模型列表变了），后台刷新缓存。
		m.cat.NoteSessionOptions(spec.ID, setup.ConfigOptions)
	}
	if _, err := ap.applyConfig(sctx, spec, applyChanges{mode: true, model: true, effort: true}, row); err != nil {
		code := apitypes.ErrConfigRejected
		if errors.Is(err, acpclient.ErrDisconnected) {
			code = apitypes.ErrAgentStartFailed
		}
		l.failStart(ap, code, l.describe(ap, "应用配置失败", err), firstTurn)
		return
	}

	l.mu.Lock()
	if l.closingFlag || m.closing.Load() {
		l.mu.Unlock()
		l.closeProcess(m.stopCtx, ap)
		return
	}
	l.proc = ap
	l.row.ACPSessionID = setup.SessionID
	l.lastUsed = time.Now()
	l.setStatusLocked(apitypes.SessionReady, nil, firstTurn)
	l.mu.Unlock()
	m.wg.Add(1)
	go l.watch(ap)
}

// failStart 处理启动失败：结束进程；服务正在退出时会话变为 detached，排队的轮次保留；
// 否则会话变为 failed，排队中的轮次全部失败，并发 error 事件。
func (l *live) failStart(ap *agentProc, code, msg, turnID string) {
	m := l.m
	if ap != nil {
		ap.proc.StopContext(m.stopCtx, agents.CloseStdinGrace, agents.TermGrace)
		l.deleteProcessRecord(ap)
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	if m.closing.Load() || l.closingFlag {
		l.setStatusLocked(apitypes.SessionDetached, nil, turnID)
		return
	}
	m.log.Warn("执行器启动失败", "session", l.id, "code", code, "err", msg)
	info := &apitypes.ErrorInfo{Code: code, Message: msg}
	l.setStatusLocked(apitypes.SessionFailed, info, turnID)
	for _, id := range l.queue {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		t, err := m.db.GetTurn(ctx, id)
		cancel()
		if err != nil {
			continue
		}
		t.Status = apitypes.TurnFailed
		t.ErrorJSON = json.RawMessage(errorJSON(code, msg))
		l.finishTurnLocked(t)
	}
	l.queue = nil
	m.publish(l.id, turnID, events.Error, apitypes.ErrorInfo{Code: code, Message: msg})
}

// describe 给错误补上说明；执行器已退出时附上 stderr 的最后几行。
func (l *live) describe(ap *agentProc, what string, err error) string {
	msg := what + "：" + err.Error()
	if errors.Is(err, acpclient.ErrDisconnected) || ap.proc.ExitState() != nil {
		msg += exitSummary(ap.proc)
	}
	return msg
}

// exitSummary 等进程退出（最多 2 秒）后返回退出码和 stderr 的最后几行。
func exitSummary(p *supervisor.Process) string {
	select {
	case <-p.Done():
	case <-time.After(2 * time.Second):
	}
	var b strings.Builder
	if st := p.ExitState(); st != nil {
		fmt.Fprintf(&b, "（%s）", st.String())
	}
	if tail := p.StderrTail(CrashTailLines); len(tail) > 0 {
		b.WriteString("\nstderr 最后几行：\n" + strings.Join(tail, "\n"))
	}
	return b.String()
}

// applyChanges 指出要应用哪些设置。
type applyChanges struct{ mode, model, effort bool }

// configSetting 的 key 为空时表示原生模式。value 为 nil 表示无法得知修改前的值。
type configSetting struct {
	key   string
	value any
}

func (ap *agentProc) currentSetting(key string) configSetting {
	s := configSetting{key: key}
	if key == "" && ap.modeID != "" {
		s.value = ap.modeID
	}
	for _, opt := range ap.configOptions {
		if opt.ID == key && opt.CurrentValue != "" {
			s.value = opt.CurrentValue
			if opt.Type == "boolean" {
				s.value = opt.CurrentValue == "true"
			}
			break
		}
	}
	return s
}

func (ap *agentProc) set(ctx context.Context, s configSetting) error {
	if s.value == nil {
		return fmt.Errorf("无法确定配置 %q 的原值", s.key)
	}
	if s.key == "" {
		mode := s.value.(string)
		if err := ap.conn.SetMode(ctx, ap.acpID, mode); err != nil {
			return err
		}
		ap.modeID = mode
		return nil
	}
	opts, err := ap.conn.SetConfigOption(ctx, ap.acpID, s.key, s.value)
	if err != nil {
		return err
	}
	if opts != nil {
		ap.configOptions = opts
	} else {
		for i := range ap.configOptions {
			if ap.configOptions[i].ID == s.key {
				ap.configOptions[i].CurrentValue = fmt.Sprint(s.value)
			}
		}
	}
	return nil
}

// applyConfig 依次应用：权限档映射里的 acp_mode（set_mode）和 config（set_config_option），
// model（category 为 model 的配置项），effort（category 为 thought_level 的配置项）。
// 每次更新前记录实际值（包括未显式指定的默认模型），供 PATCH 失败时逆序恢复。
func (ap *agentProc) applyConfig(ctx context.Context, spec agents.Spec, what applyChanges, row store.Session) ([]configSetting, error) {
	ctx, cancel := context.WithTimeout(ctx, ConfigTimeout)
	defer cancel()
	var undo []configSetting
	apply := func(key string, value any) error {
		before := ap.currentSetting(key)
		err := ap.set(ctx, configSetting{key, value})
		// 明确拒绝的请求没有生效。断连或超时时不能确认，必须连同这次修改一起恢复。
		if err == nil || acpclient.ErrorCode(err) == 0 {
			undo = append(undo, before)
		}
		return err
	}
	if what.mode {
		ms := spec.Modes[row.Mode]
		if ms.ACPMode != "" {
			if err := apply("", ms.ACPMode); err != nil {
				return undo, fmt.Errorf("set_mode %s：%w", ms.ACPMode, err)
			}
		}
		for _, key := range slices.Sorted(maps.Keys(ms.Config)) {
			if err := apply(key, ms.Config[key]); err != nil {
				return undo, fmt.Errorf("set_config_option %s：%w", key, err)
			}
		}
	}
	set := func(name, category, value string) error {
		if value == "" {
			return nil
		}
		opt, ok := acpclient.FindCategory(ap.configOptions, category)
		if !ok {
			return fmt.Errorf("执行器没有 category 为 %s 的配置项，无法设置 %s", category, name)
		}
		if err := apply(opt.ID, value); err != nil {
			return fmt.Errorf("设置 %s 为 %s：%w", name, value, err)
		}
		return nil
	}
	if what.model {
		if err := set("model", acpclient.CategoryModel, row.Model); err != nil {
			return undo, err
		}
	}
	if what.effort {
		if err := set("effort", acpclient.CategoryThoughtLevel, row.Effort); err != nil {
			return undo, err
		}
	}
	return undo, nil
}

// rollback 在 opMu 下执行。无法恢复原值时摘除进程，后续轮次只能按库里的原设置重新续接。
func (l *live) rollback(ap *agentProc, undo []configSetting) {
	ctx, cancel := context.WithTimeout(l.m.stopCtx, ConfigTimeout)
	defer cancel()
	var failed bool
	for _, setting := range slices.Backward(undo) {
		if err := ap.set(ctx, setting); err != nil {
			l.m.log.Error("恢复执行器配置失败", "session", l.id, "key", setting.key, "err", err)
			failed = true
		}
	}
	if !failed {
		return
	}
	l.mu.Lock()
	if l.proc != ap {
		l.mu.Unlock()
		return
	}
	l.proc = nil
	l.setStatusLocked(apitypes.SessionDetached, nil, "")
	l.mu.Unlock()
	l.closeProcess(l.m.stopCtx, ap)
}

// ---- 执行轮次 ----

// runTurn 执行一个轮次：发 session/prompt，等执行器回复或进程退出，按结束原因写入最终状态。
func (l *live) runTurn(rt *runningTurn) {
	m := l.m
	ap := rt.proc
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	t, err := m.db.GetTurn(ctx, rt.id)
	cancel()
	if err != nil {
		m.log.Error("读取轮次失败", "turn", rt.id, "err", err)
		l.mu.Lock()
		l.running = nil
		l.mu.Unlock()
		close(rt.done)
		return
	}
	rt.prompt = t.Prompt
	l.mu.Lock()
	if rt.cancelRequested {
		// 还没发 prompt 就被取消了：不接触执行器。
		t.Status = apitypes.TurnCanceled
		l.running = nil
		l.finishTurnLocked(t)
		close(rt.done)
		l.mu.Unlock()
		return
	}
	t.Status = apitypes.TurnRunning
	t.StartedAt = store.Now()
	if err := m.write(func(ctx context.Context, tx *store.Tx) error { return tx.UpdateTurn(ctx, t) }); err != nil {
		// 未能持久化 running 时绝不发送 prompt。若连失败状态也写不进去，恢复时仍可安全重试。
		m.log.Error("保存轮次运行状态失败，未提交指令", "turn", t.ID, "err", err)
		t.Status, t.StartedAt = apitypes.TurnFailed, time.Time{}
		t.ErrorJSON = json.RawMessage(errorJSON(apitypes.CodeInternal, "保存轮次运行状态失败，未提交指令"))
		l.running = nil
		l.finishTurnLocked(t)
		close(rt.done)
		l.mu.Unlock()
		return
	}
	l.setStatusLocked(apitypes.SessionBusy, nil, t.ID)
	m.publish(l.id, t.ID, events.TurnStarted, turnView(t))
	l.mu.Unlock()

	// 进程退出但输出没有关闭（例如孙进程还开着管道）时，也要让 prompt 结束。
	pctx, pcancel := context.WithCancel(context.Background())
	go func() {
		select {
		case <-ap.proc.Done():
			pcancel()
		case <-pctx.Done():
		}
	}()
	res, perr := ap.conn.Prompt(pctx, ap.acpID, t.Prompt)
	exited := ap.proc.ExitState() != nil || errors.Is(perr, acpclient.ErrDisconnected) || (perr != nil && pctx.Err() != nil)
	pcancel()

	var errInfo *apitypes.ErrorInfo
	var crash string
	if exited {
		// 连接断了：给进程一点时间自己退出（保留真实的退出码），再结束进程组里剩下的进程。
		select {
		case <-ap.proc.Exited():
		case <-time.After(2 * time.Second):
		}
		if ap.proc.ExitState() == nil || supervisor.GroupAlive(ap.proc.PGID()) {
			ap.proc.Kill()
		}
		// 在拿锁之前等 stderr 读完：onStderr 也要拿 l.mu，拿着锁等会让最后几行 stderr 晚 1 秒才发出，
		// 并且因为这一轮已经结束而记不到它上面。
		crash = exitSummary(ap.proc)
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	cancelReq, interrupt := rt.cancelRequested, rt.interrupt
	switch {
	case interrupt:
		t.Status = apitypes.TurnInterrupted
	case cancelReq:
		t.Status = apitypes.TurnCanceled
	case exited:
		t.Status = apitypes.TurnFailed
		errInfo = &apitypes.ErrorInfo{Code: apitypes.ErrAgentCrashed, Message: "执行器进程在轮次中途退出" + crash}
	case perr != nil:
		t.Status = apitypes.TurnFailed
		errInfo = &apitypes.ErrorInfo{Code: apitypes.ErrAgentError, Message: perr.Error()}
	default:
		switch res.StopReason {
		case acpclient.StopCancelled:
			// 服务没有取消这一轮，执行器自己以 cancelled 结束：多半是审批被拒绝之后（Codex、OpenCode、Claude 都这样）。
			t.Status = apitypes.TurnFailed
			if rt.rejected {
				errInfo = &apitypes.ErrorInfo{Code: apitypes.ErrPermissionRejected, Message: "审批被拒绝后，执行器以 cancelled 结束了这一轮"}
			} else {
				errInfo = &apitypes.ErrorInfo{Code: apitypes.ErrAgentCancelled, Message: "执行器自己以 cancelled 结束了这一轮（服务没有发出取消）"}
			}
		case acpclient.StopRefusal:
			t.Status = apitypes.TurnFailed
			errInfo = &apitypes.ErrorInfo{Code: apitypes.ErrRefusal, Message: "执行器拒绝了这个请求（refusal）"}
		default: // end_turn、max_tokens、max_turn_requests，以及以后新增的结束原因
			t.Status = apitypes.TurnSucceeded
		}
	}
	if res != nil {
		t.StopReason = res.StopReason
		t.UsageJSON = res.Usage
	}
	t.ResultText = rt.text.String()
	if errInfo != nil && t.Status == apitypes.TurnFailed {
		t.ErrorJSON = json.RawMessage(errorJSON(errInfo.Code, errInfo.Message))
	}
	// 执行器没有回复的审批（例如进程已退出）记为过期。
	for _, p := range l.pending {
		if p.turnID == rt.id {
			l.resolvePendingLocked(p, apitypes.PermissionExpired, apitypes.DecidedByShutdown, "", acpclient.PermissionOutcome{Cancelled: true})
		}
	}
	l.running = nil
	l.lastUsed = time.Now()
	if exited && l.proc == ap {
		l.proc = nil
		var lastErr *apitypes.ErrorInfo
		if t.Status == apitypes.TurnFailed {
			lastErr = errInfo
		}
		l.setStatusLocked(apitypes.SessionDetached, lastErr, t.ID)
		l.deleteProcessRecord(ap)
	} else if !interrupt {
		l.setStatusLocked(apitypes.SessionReady, nil, t.ID)
	}
	l.finishTurnLocked(t)
	close(rt.done)
	m.log.Info("轮次结束", "session", l.id, "turn", t.ID, "status", t.Status, "stop_reason", t.StopReason)
}

// cancelRunningLocked 对运行中的轮次执行取消流程：给这一轮所有未回复的审批回复 cancelled，发 session/cancel；
// 5 秒后还没结束就向进程组发 SIGTERM，再过 5 秒发 SIGKILL。interrupt 为 true 表示服务退出（最终状态记为 interrupted，
// 审批记为 expired）。ctx 不为 nil 时，它结束后立即 SIGKILL。
func (l *live) cancelRunningLocked(rt *runningTurn, interrupt bool, ctx context.Context) {
	if interrupt {
		rt.interrupt = true
	}
	status, by := apitypes.PermissionResolved, apitypes.DecidedByUser
	if interrupt {
		status, by = apitypes.PermissionExpired, apitypes.DecidedByShutdown
	}
	for _, p := range l.pending {
		if p.turnID == rt.id {
			l.resolvePendingLocked(p, status, by, "", acpclient.PermissionOutcome{Cancelled: true})
		}
	}
	if rt.cancelRequested {
		return
	}
	rt.cancelRequested = true
	if ctx == nil {
		ctx = context.Background()
	}
	ap := rt.proc
	// ACP 可能阻塞在写锁或 stdin，不能用通知返回的时间作为升级信号的起点。
	timer := time.NewTimer(CancelGrace)
	l.m.wg.Go(func() {
		defer timer.Stop()
		for _, sig := range []syscall.Signal{syscall.SIGTERM, syscall.SIGKILL} {
			select {
			case <-rt.done:
				return
			case <-timer.C:
			case <-ctx.Done():
				sig = syscall.SIGKILL
			}
			l.m.log.Warn("取消后轮次没有按时结束，向执行器进程组发信号", "session", l.id, "turn", rt.id, "signal", sig)
			ap.proc.Signal(sig)
			if sig == syscall.SIGKILL {
				return
			}
			timer.Reset(KillGrace)
		}
	})
	l.m.wg.Go(func() {
		cctx, cancel := context.WithTimeout(ctx, CancelGrace)
		defer cancel()
		if err := ap.conn.Cancel(cctx, ap.acpID); err != nil {
			l.m.log.Debug("发送 session/cancel 失败", "session", l.id, "err", err)
		}
	})
}

// ---- 审批 ----

// resolvePendingLocked 给等待中的审批一个结果：写库（审批和轮次状态），回复执行器，发 permission.resolved。
func (l *live) resolvePendingLocked(p *pendingPermission, status, decidedBy, optionID string, out acpclient.PermissionOutcome) (store.Permission, error) {
	if l.pending[p.id] != p {
		return store.Permission{}, store.ErrNotFound
	}
	now := store.Now()
	stillPending := false
	for _, other := range l.pending {
		stillPending = stillPending || (other != p && other.turnID == p.turnID)
	}
	var row store.Permission
	err := l.m.write(func(ctx context.Context, tx *store.Tx) error {
		cur, err := tx.GetPermission(ctx, p.id)
		if err != nil {
			return err
		}
		cur.Status, cur.DecidedBy, cur.DecisionOptionID, cur.DecidedAt = status, decidedBy, optionID, now
		if err := tx.UpdatePermission(ctx, cur); err != nil {
			return err
		}
		row = cur
		if !stillPending {
			t, err := tx.GetTurn(ctx, p.turnID)
			if err != nil {
				return err
			}
			if t.Status == apitypes.TurnAwaitingApproval {
				t.Status = apitypes.TurnRunning
				return tx.UpdateTurn(ctx, t)
			}
		}
		return nil
	})
	if err != nil {
		l.m.log.Error("保存审批结果失败", "permission", p.id, "err", err)
		if decidedBy == apitypes.DecidedByUser && !out.Cancelled {
			// 用户可以重试，原审批的超时仍然有效。
			return store.Permission{}, err
		}
		// 超时、断连和轮次结束时已经无法重试，只能安全取消，释放等待回复的协程。
		out = acpclient.PermissionOutcome{Cancelled: true}
	}
	delete(l.pending, p.id)
	if p.timer != nil {
		p.timer.Stop()
	}
	if rt := l.running; rt != nil && rt.id == p.turnID && (decidedBy == apitypes.DecidedByTimeout || isReject(p.options, optionID)) {
		rt.rejected = true
	}
	p.reply <- out
	if err == nil {
		l.m.publish(l.id, p.turnID, events.PermissionResolved, permissionView(row))
	}
	return row, err
}

// expire 是审批超时的回调：按拒绝处理（选 reject_once，没有就回复 cancelled），decided_by 为 timeout。
func (l *live) expire(p *pendingPermission) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if _, ok := l.pending[p.id]; !ok {
		return
	}
	opts := make([]policy.Option, 0, len(p.options))
	for _, o := range p.options {
		opts = append(opts, policy.Option{ID: o.ID, Kind: o.Kind})
	}
	id, ok := policy.PickOption(opts, false)
	out := acpclient.PermissionOutcome{Cancelled: !ok, OptionID: id}
	l.resolvePendingLocked(p, apitypes.PermissionExpired, apitypes.DecidedByTimeout, id, out)
}

// ---- 进程的结束 ----

// watch 等进程退出。空闲时退出（不在轮次里）的，会话变为 detached；轮次里的退出由 runTurn 处理。
func (l *live) watch(ap *agentProc) {
	defer l.m.wg.Done()
	select {
	case <-ap.proc.Done():
	case <-l.m.stop:
		return
	}
	l.mu.Lock()
	if l.proc != ap || (l.running != nil && l.running.proc == ap) {
		l.mu.Unlock()
		return
	}
	l.proc = nil
	l.stopIdleLocked()
	if supervisor.GroupAlive(ap.proc.PGID()) {
		ap.proc.Kill()
	}
	info := &apitypes.ErrorInfo{Code: apitypes.ErrAgentCrashed, Message: "执行器进程意外退出" + exitSummary(ap.proc)}
	l.m.log.Warn("执行器进程在空闲时退出", "session", l.id)
	l.setStatusLocked(apitypes.SessionDetached, info, "")
	l.mu.Unlock()
	l.deleteProcessRecord(ap)
}

// closeProcess 按关闭顺序结束执行器（执行计划 §10）：支持时先 session/close；关闭 stdin 等 3 秒；
// SIGTERM 等 5 秒；SIGKILL；删除 processes 表里的记录。ctx 结束时立即 SIGKILL。
func (l *live) closeProcess(ctx context.Context, ap *agentProc) {
	if ap.caps.CloseSession && ap.acpID != "" && ap.proc.ExitState() == nil {
		cctx, cancel := context.WithTimeout(ctx, CloseRequestTimeout)
		if err := ap.conn.CloseSession(cctx, ap.acpID); err != nil {
			l.m.log.Debug("session/close 失败", "session", l.id, "err", err)
		}
		cancel()
	}
	ap.proc.StopContext(ctx, agents.CloseStdinGrace, agents.TermGrace)
	l.deleteProcessRecord(ap)
}

func (l *live) deleteProcessRecord(ap *agentProc) {
	defer func() { <-l.m.liveSlots }()
	ap.proc.CloseStdin()
	pid := ap.proc.PID()
	if err := l.m.write(func(ctx context.Context, tx *store.Tx) error { return tx.DeleteProcess(ctx, l.id, pid) }); err != nil {
		l.m.log.Error("删除进程记录失败", "session", l.id, "err", err)
	}
}

// idleLocked 报告会话是否空闲：有进程、没有轮次在运行或排队、没有在启动。
func (l *live) idleLocked() bool {
	return l.proc != nil && l.running == nil && len(l.queue) == 0 && !l.worker && !l.closingFlag && !l.patching
}

// armIdleLocked 开始空闲计时：idle_timeout 之后回收进程。
func (l *live) armIdleLocked() {
	l.stopIdleLocked()
	if !l.idleLocked() {
		return
	}
	l.idle = time.AfterFunc(l.m.cfg.Limits.IdleTimeout.D(), func() { l.reclaim("空闲超过 idle_timeout") })
	l.m.notifyIdle()
}

func (l *live) stopIdleLocked() {
	if l.idle != nil {
		l.idle.Stop()
		l.idle = nil
	}
}

// reclaim 回收空闲会话的进程，会话变为 detached；不空闲时什么也不做。返回是否回收了。
func (l *live) reclaim(reason string) bool {
	if l.m.closing.Load() {
		return false
	}
	l.mu.Lock()
	if !l.idleLocked() {
		l.mu.Unlock()
		return false
	}
	ap := l.proc
	l.proc = nil
	l.stopIdleLocked()
	l.setStatusLocked(apitypes.SessionDetached, nil, "")
	l.reclaiming.Add(1)
	l.mu.Unlock()
	l.m.log.Info("回收执行器进程", "session", l.id, "reason", reason)
	l.m.wg.Add(1)
	go func() {
		defer l.m.wg.Done()
		defer l.reclaiming.Done()
		l.closeProcess(l.m.stopCtx, ap)
	}()
	return true
}

// shutdown 是服务退出时对一个会话的处理：中断运行中的轮次，关闭进程，会话变为 detached。
func (l *live) shutdown(ctx context.Context) {
	l.mu.Lock()
	l.stopIdleLocked()
	rt := l.running
	if rt != nil {
		l.cancelRunningLocked(rt, true, ctx)
	}
	l.mu.Unlock()
	if rt != nil {
		select {
		case <-rt.done:
		case <-ctx.Done():
		}
	}
	l.mu.Lock()
	ap := l.proc
	l.proc = nil
	if ap != nil || l.row.Status == apitypes.SessionBusy || l.row.Status == apitypes.SessionReady || l.row.Status == apitypes.SessionStarting {
		if l.row.Status != apitypes.SessionClosed && l.row.Status != apitypes.SessionFailed {
			l.setStatusLocked(apitypes.SessionDetached, nil, "")
		}
	}
	l.mu.Unlock()
	if ap != nil {
		l.closeProcess(ctx, ap)
	}
}

// isReject 报告 optionID 是不是拒绝类的选项（按 kind 判断，不看 optionId 本身）。
func isReject(options []acpclient.PermissionOption, optionID string) bool {
	for _, o := range options {
		if o.ID == optionID {
			return o.Kind == policy.OptionRejectOnce || o.Kind == policy.OptionRejectAlways
		}
	}
	return false
}
