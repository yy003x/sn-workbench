package store

import (
	"context"
	"database/sql"
	"encoding/base64"
	"fmt"
	"strings"
	"time"
)

// Session 是 sessions 表的一行。可空的文本列用空字符串表示 NULL，可空的时间列用零值表示 NULL。
type Session struct {
	ID           string
	AgentID      string
	Workspace    string
	Mode         string
	Model        string
	Effort       string
	Title        string
	ACPSessionID string
	Status       string
	LastError    string
	CreatedAt    time.Time
	UpdatedAt    time.Time
	ClosedAt     time.Time
}

const sessionColumns = `id, agent_id, workspace, mode, model, effort, title, acp_session_id, status,
	last_error, created_at, updated_at, closed_at`

func scanSession(s scanner) (Session, error) {
	var (
		out                                    Session
		model, effort, title, acpID, lastError sql.NullString
		createdAt, updatedAt, closedAt         sql.NullString
	)
	if err := s.Scan(&out.ID, &out.AgentID, &out.Workspace, &out.Mode, &model, &effort, &title, &acpID,
		&out.Status, &lastError, &createdAt, &updatedAt, &closedAt); err != nil {
		return Session{}, err
	}
	out.Model, out.Effort, out.Title, out.ACPSessionID, out.LastError = model.String, effort.String, title.String, acpID.String, lastError.String
	err := parseTimes([]*time.Time{&out.CreatedAt, &out.UpdatedAt, &out.ClosedAt}, []sql.NullString{createdAt, updatedAt, closedAt})
	return out, err
}

// GetSession 按 id 读取会话；不存在时返回 ErrNotFound。
func (r Reader) GetSession(ctx context.Context, id string) (Session, error) {
	row := r.q.QueryRowContext(ctx, `SELECT `+sessionColumns+` FROM sessions WHERE id = ?`, id)
	s, err := scanSession(row)
	return s, notFound(err)
}

// SessionQuery 是会话列表的筛选条件。空字段不参与筛选。
type SessionQuery struct {
	Status    string
	AgentID   string
	Workspace string
	// Limit 为 0 时取 50，最大 500。
	Limit int
	// Cursor 是上一页返回的 next_cursor。
	Cursor string
}

// ListSessions 按 updated_at 倒序（同一时间按 id 倒序）返回一页会话，以及下一页的游标（没有下一页时为空）。
func (r Reader) ListSessions(ctx context.Context, q SessionQuery) ([]Session, string, error) {
	limit := q.Limit
	if limit <= 0 {
		limit = 50
	}
	limit = min(limit, 500)
	var where []string
	var args []any
	for _, f := range []struct{ col, val string }{{"status", q.Status}, {"agent_id", q.AgentID}, {"workspace", q.Workspace}} {
		if f.val != "" {
			where = append(where, f.col+" = ?")
			args = append(args, f.val)
		}
	}
	if q.Cursor != "" {
		updatedAt, id, err := decodeCursor(q.Cursor)
		if err != nil {
			return nil, "", err
		}
		where = append(where, "(updated_at < ? OR (updated_at = ? AND id < ?))")
		args = append(args, updatedAt, updatedAt, id)
	}
	query := `SELECT ` + sessionColumns + ` FROM sessions`
	if len(where) > 0 {
		query += " WHERE " + strings.Join(where, " AND ")
	}
	query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
	args = append(args, limit+1)
	rows, err := r.q.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, "", err
	}
	defer rows.Close()
	out := []Session{}
	for rows.Next() {
		s, err := scanSession(rows)
		if err != nil {
			return nil, "", err
		}
		out = append(out, s)
	}
	if err := rows.Err(); err != nil {
		return nil, "", err
	}
	next := ""
	if len(out) > limit {
		out = out[:limit]
		last := out[limit-1]
		next = encodeCursor(FormatTime(last.UpdatedAt), last.ID)
	}
	return out, next, nil
}

// ErrBadCursor 表示游标无法解析。
var ErrBadCursor = fmt.Errorf("游标无效")

func encodeCursor(updatedAt, id string) string {
	return base64.RawURLEncoding.EncodeToString([]byte(updatedAt + "|" + id))
}

func decodeCursor(c string) (string, string, error) {
	raw, err := base64.RawURLEncoding.DecodeString(c)
	if err != nil {
		return "", "", ErrBadCursor
	}
	updatedAt, id, ok := strings.Cut(string(raw), "|")
	if !ok || updatedAt == "" || id == "" {
		return "", "", ErrBadCursor
	}
	return updatedAt, id, nil
}

// ListSessionsByStatus 返回处于给定状态之一的全部会话，按创建时间排序（重启恢复用）。
func (r Reader) ListSessionsByStatus(ctx context.Context, statuses ...string) ([]Session, error) {
	if len(statuses) == 0 {
		return []Session{}, nil
	}
	rows, err := r.q.QueryContext(ctx, `SELECT `+sessionColumns+` FROM sessions WHERE status IN (`+placeholders(len(statuses))+`)
		ORDER BY created_at, id`, stringArgs(statuses)...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Session{}
	for rows.Next() {
		s, err := scanSession(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, s)
	}
	return out, rows.Err()
}

// InsertSession 插入一个会话。
func (t *Tx) InsertSession(ctx context.Context, s Session) error {
	_, err := t.tx.ExecContext(ctx, `INSERT INTO sessions (`+sessionColumns+`) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)`,
		s.ID, s.AgentID, s.Workspace, s.Mode, nullString(s.Model), nullString(s.Effort), nullString(s.Title),
		nullString(s.ACPSessionID), s.Status, nullString(s.LastError), FormatTime(s.CreatedAt), FormatTime(s.UpdatedAt),
		nullTime(s.ClosedAt))
	return err
}

// UpdateSession 按 id 更新会话的全部可变列（agent_id、workspace、created_at 不变）；不存在时返回 ErrNotFound。
func (t *Tx) UpdateSession(ctx context.Context, s Session) error {
	res, err := t.tx.ExecContext(ctx, `UPDATE sessions SET mode = ?, model = ?, effort = ?, title = ?, acp_session_id = ?,
		status = ?, last_error = ?, updated_at = ?, closed_at = ? WHERE id = ?`,
		s.Mode, nullString(s.Model), nullString(s.Effort), nullString(s.Title), nullString(s.ACPSessionID),
		s.Status, nullString(s.LastError), FormatTime(s.UpdatedAt), nullTime(s.ClosedAt), s.ID)
	return affected(res, err)
}

// DeleteSession 删除会话和它的轮次、事件、审批记录、进程记录；不存在时返回 ErrNotFound。
// 进程记录是清理残留进程的依据，调用方要先确认会话的执行器进程已经结束。
func (t *Tx) DeleteSession(ctx context.Context, id string) error {
	for _, table := range []string{"permissions", "events", "turns", "processes"} {
		if _, err := t.tx.ExecContext(ctx, `DELETE FROM `+table+` WHERE session_id = ?`, id); err != nil {
			return err
		}
	}
	res, err := t.tx.ExecContext(ctx, `DELETE FROM sessions WHERE id = ?`, id)
	return affected(res, err)
}

// SetSessionStatus 把处于 from 中任一状态的会话改为 to，返回改动的行数（重启恢复用，例如 starting/ready/busy → detached）。
func (t *Tx) SetSessionStatus(ctx context.Context, to string, now time.Time, from ...string) (int64, error) {
	if len(from) == 0 {
		return 0, nil
	}
	args := append([]any{to, FormatTime(now)}, stringArgs(from)...)
	res, err := t.tx.ExecContext(ctx, `UPDATE sessions SET status = ?, updated_at = ? WHERE status IN (`+placeholders(len(from))+`)`, args...)
	if err != nil {
		return 0, err
	}
	return res.RowsAffected()
}

func affected(res sql.Result, err error) error {
	if err != nil {
		return err
	}
	n, err := res.RowsAffected()
	if err != nil {
		return err
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// SessionCount 是会话的轮次数和待审批数。
type SessionCount struct {
	Turns              int
	PendingPermissions int
}

// SessionCounts 返回每个会话的轮次数和待审批数；没有轮次的会话不在结果里（即两项都为 0）。
func (r Reader) SessionCounts(ctx context.Context, ids ...string) (map[string]SessionCount, error) {
	out := map[string]SessionCount{}
	if len(ids) == 0 {
		return out, nil
	}
	in := `(` + placeholders(len(ids)) + `)`
	scan := func(query string, set func(c *SessionCount, n int)) error {
		rows, err := r.q.QueryContext(ctx, query, stringArgs(ids)...)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var id string
			var n int
			if err := rows.Scan(&id, &n); err != nil {
				return err
			}
			c := out[id]
			set(&c, n)
			out[id] = c
		}
		return rows.Err()
	}
	if err := scan(`SELECT session_id, count(*) FROM turns WHERE session_id IN `+in+` GROUP BY session_id`,
		func(c *SessionCount, n int) { c.Turns = n }); err != nil {
		return nil, err
	}
	if err := scan(`SELECT session_id, count(*) FROM permissions WHERE status = 'pending' AND session_id IN `+in+` GROUP BY session_id`,
		func(c *SessionCount, n int) { c.PendingPermissions = n }); err != nil {
		return nil, err
	}
	return out, nil
}
