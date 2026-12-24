//go:build unix

package session

import (
	"context"
	"encoding/json"
	"errors"
	"time"
	"unicode/utf8"

	"sn-workbench/apps/internal/acpclient"
	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
	"sn-workbench/apps/internal/policy"
	"sn-workbench/apps/internal/store"
)

// agent.stderr 事件的限制（执行计划 §8）。
const (
	stderrPerSecond = 5
	stderrMaxBytes  = 2048
)

// handler 处理一个执行器进程发来的 update、审批请求和 fs 读写（acpclient.Handler）。
type handler struct {
	l  *live
	ap *agentProc
}

// Update 把 update 原样作为 agent.update 事件写入；在轮次里时记到这一轮，并拼接消息文本。
func (h *handler) Update(_ string, u acpclient.Update) {
	l := h.l
	l.mu.Lock()
	defer l.mu.Unlock()
	turnID := ""
	if rt := l.running; rt != nil && rt.proc == h.ap {
		turnID = rt.id
		if u.Kind == acpclient.UpdateAgentMessageChunk {
			rt.text.WriteString(u.Text)
		}
	}
	l.m.publish(l.id, turnID, events.AgentUpdate, u.Raw)
}

// RequestPermission 按 §9 的决策表处理审批请求：策略直接允许或拒绝的立即回复；需要问用户的记为 pending，
// 等用户选择、超时或轮次结束。所有请求都写入 permissions 表。
func (h *handler) RequestPermission(ctx context.Context, req acpclient.PermissionRequest) (acpclient.PermissionOutcome, error) {
	out, p := h.decide(req)
	if p == nil {
		return out, nil
	}
	select {
	case out = <-p.reply:
	case <-ctx.Done():
		// 执行器断开或撤回了请求。
		l := h.l
		l.mu.Lock()
		l.resolvePendingLocked(p, apitypes.PermissionExpired, apitypes.DecidedByShutdown, "", acpclient.PermissionOutcome{Cancelled: true})
		l.mu.Unlock()
		out = <-p.reply
	}
	return out, nil
}

// decide 按策略处理审批请求。需要问用户时返回等待中的审批（结果从它的 reply 里取），否则直接返回结果。
func (h *handler) decide(req acpclient.PermissionRequest) (acpclient.PermissionOutcome, *pendingPermission) {
	l, m := h.l, h.l.m
	cancelled := acpclient.PermissionOutcome{Cancelled: true}
	toolCall := req.ToolCall
	if len(toolCall) == 0 {
		toolCall = json.RawMessage("{}")
	}
	opts := make([]apitypes.PermissionOption, 0, len(req.Options))
	popts := make([]policy.Option, 0, len(req.Options))
	for _, o := range req.Options {
		opts = append(opts, apitypes.PermissionOption{OptionID: o.ID, Name: o.Name, Kind: o.Kind})
		popts = append(popts, policy.Option{ID: o.ID, Kind: o.Kind})
	}
	optionsJSON, _ := json.Marshal(opts)

	l.mu.Lock()
	defer l.mu.Unlock()
	rt := l.running
	if rt == nil || rt.proc != h.ap {
		// 不在轮次里的审批请求没有可以挂靠的轮次，不写表，直接回复 cancelled。
		m.log.Warn("轮次之外的审批请求，已回复 cancelled", "session", l.id, "kind", req.Kind)
		return cancelled, nil
	}
	now := store.Now()
	row := store.Permission{
		ID: newID(permissionPrefix), SessionID: l.id, TurnID: rt.id, ToolCallJSON: toolCall, OptionsJSON: optionsJSON,
		Status: apitypes.PermissionPending, CreatedAt: now,
	}
	if rt.cancelRequested {
		// 轮次正在取消：按取消处理。
		l.recordDecidedLocked(row, apitypes.DecidedByUser, "")
		return cancelled, nil
	}
	decision := policy.Decide(policy.Request{
		Tier: l.row.Mode, Kind: req.Kind, Locations: req.Locations, Workspace: l.row.Workspace, AllowFetch: m.cfg.Policy.AllowFetch,
	})
	if decision != policy.Ask {
		if decision == policy.Reject {
			rt.rejected = true
		}
		id, ok := policy.PickOption(popts, decision == policy.Allow)
		if err := l.recordDecidedLocked(row, apitypes.DecidedByPolicy, id); err != nil {
			return cancelled, nil
		}
		m.log.Info("审批由策略决定", "session", l.id, "turn", rt.id, "kind", policy.NormalizeKind(req.Kind), "decision", decision.String(), "option", id)
		if !ok {
			return cancelled, nil
		}
		return acpclient.PermissionOutcome{OptionID: id}, nil
	}

	timeout := m.cfg.Limits.ApprovalTimeout.D()
	row.ExpiresAt = now.Add(timeout)
	err := m.write(func(ctx context.Context, tx *store.Tx) error {
		if err := tx.InsertPermission(ctx, row); err != nil {
			return err
		}
		t, err := tx.GetTurn(ctx, rt.id)
		if err != nil {
			return err
		}
		if t.Status == apitypes.TurnRunning {
			t.Status = apitypes.TurnAwaitingApproval
			return tx.UpdateTurn(ctx, t)
		}
		return nil
	})
	if err != nil {
		m.log.Error("保存审批请求失败，已回复 cancelled", "session", l.id, "err", err)
		return cancelled, nil
	}
	p := &pendingPermission{id: row.ID, turnID: rt.id, options: req.Options, reply: make(chan acpclient.PermissionOutcome, 1)}
	l.pending[p.id] = p
	p.timer = time.AfterFunc(timeout, func() { l.expire(p) })
	m.publish(l.id, rt.id, events.PermissionRequested, permissionView(row))
	return acpclient.PermissionOutcome{}, p
}

// recordDecidedLocked 写入一条已经有结果的审批（策略决定或轮次正在取消），并依次发 permission.requested 和
// permission.resolved。
func (l *live) recordDecidedLocked(row store.Permission, decidedBy, optionID string) error {
	requested := row
	row.Status, row.DecidedBy, row.DecisionOptionID, row.DecidedAt = apitypes.PermissionResolved, decidedBy, optionID, store.Now()
	if err := l.m.write(func(ctx context.Context, tx *store.Tx) error { return tx.InsertPermission(ctx, row) }); err != nil {
		l.m.log.Error("保存审批记录失败", "session", l.id, "err", err)
		return err
	}
	l.m.publish(l.id, row.TurnID, events.PermissionRequested, permissionView(requested))
	l.m.publish(l.id, row.TurnID, events.PermissionResolved, permissionView(row))
	return nil
}

// ReadTextFile 处理 fs/read_text_file：路径必须在工作区内。
func (h *handler) ReadTextFile(_ context.Context, req acpclient.ReadRequest) (string, error) {
	l := h.l
	l.mu.Lock()
	ws := l.row.Workspace
	l.mu.Unlock()
	text, err := policy.ReadTextFile(ws, req.Path, req.Line, req.Limit)
	if err != nil {
		return "", fsError(err)
	}
	return text, nil
}

// WriteTextFile 处理 fs/write_text_file：read-only 下一律拒绝，其他档位要求路径在工作区内。
func (h *handler) WriteTextFile(_ context.Context, req acpclient.WriteRequest) error {
	l := h.l
	l.mu.Lock()
	tier, ws := l.row.Mode, l.row.Workspace
	l.mu.Unlock()
	if err := policy.WriteTextFile(tier, ws, req.Path, req.Content); err != nil {
		l.m.log.Info("拒绝或无法写入文件", "session", l.id, "err", err)
		return fsError(err)
	}
	l.m.log.Info("执行器写入了文件", "session", l.id, "bytes", len(req.Content))
	return nil
}

// fsError 把 fs 读写的错误转换为 JSON-RPC 错误：拒绝和路径问题用 -32602，文件不存在用 -32002，其他用 -32603。
func fsError(err error) error {
	switch {
	case policy.IsDenied(err):
		return &acpclient.Error{Code: acpclient.CodeInvalidParams, Message: "permission denied: " + err.Error()}
	case errors.Is(err, policy.ErrNotFound):
		return &acpclient.Error{Code: acpclient.CodeResourceNotFound, Message: err.Error()}
	case errors.Is(err, policy.ErrIsDir), errors.Is(err, policy.ErrTooLarge):
		return &acpclient.Error{Code: acpclient.CodeInvalidParams, Message: err.Error()}
	}
	return &acpclient.Error{Code: acpclient.CodeInternalError, Message: err.Error()}
}

// onStderr 把执行器的 stderr 写成 agent.stderr 事件：每秒最多 5 条，每条最多 2 KB；
// 被丢弃的行数记在下一条事件的 dropped 里。
func (l *live) onStderr(line string) {
	l.mu.Lock()
	defer l.mu.Unlock()
	ok, dropped := l.stderr.allow(time.Now())
	if !ok {
		return
	}
	turnID := ""
	if l.running != nil {
		turnID = l.running.id
	}
	l.m.publish(l.id, turnID, events.AgentStderr, apitypes.StderrLine{Line: truncateUTF8(line, stderrMaxBytes), Dropped: dropped})
}

// stderrLimiter 限制任意 1 秒内最多发出 stderrPerSecond 条。
type stderrLimiter struct {
	sent    [stderrPerSecond]time.Time // 最近几条的发出时间（环形，next 指向最早的一条）
	next    int
	dropped int
}

func (s *stderrLimiter) allow(now time.Time) (bool, int) {
	if oldest := s.sent[s.next]; !oldest.IsZero() && now.Sub(oldest) < time.Second {
		s.dropped++
		return false, 0
	}
	s.sent[s.next] = now
	s.next = (s.next + 1) % len(s.sent)
	d := s.dropped
	s.dropped = 0
	return true, d
}

// truncateUTF8 把 s 截断到最多 n 字节，不切断多字节字符。
func truncateUTF8(s string, n int) string {
	if len(s) <= n {
		return s
	}
	for n > 0 && !utf8.RuneStart(s[n]) {
		n--
	}
	return s[:n]
}
