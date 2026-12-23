package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"strings"
	"time"
)

// Permission 是 permissions 表的一行。
type Permission struct {
	ID               string
	SessionID        string
	TurnID           string
	ToolCallJSON     json.RawMessage
	OptionsJSON      json.RawMessage
	Status           string // pending | resolved | expired
	DecisionOptionID string
	DecidedBy        string // policy | user | timeout | shutdown
	CreatedAt        time.Time
	ExpiresAt        time.Time
	DecidedAt        time.Time
}

const permissionColumns = `id, session_id, turn_id, tool_call_json, options_json, status, decision_option_id,
	decided_by, created_at, expires_at, decided_at`

func scanPermission(s scanner) (Permission, error) {
	var (
		out                             Permission
		toolCall, options               string
		decision, decidedBy             sql.NullString
		createdAt, expiresAt, decidedAt sql.NullString
	)
	if err := s.Scan(&out.ID, &out.SessionID, &out.TurnID, &toolCall, &options, &out.Status, &decision, &decidedBy,
		&createdAt, &expiresAt, &decidedAt); err != nil {
		return Permission{}, err
	}
	out.ToolCallJSON, out.OptionsJSON = json.RawMessage(toolCall), json.RawMessage(options)
	out.DecisionOptionID, out.DecidedBy = decision.String, decidedBy.String
	err := parseTimes([]*time.Time{&out.CreatedAt, &out.ExpiresAt, &out.DecidedAt}, []sql.NullString{createdAt, expiresAt, decidedAt})
	return out, err
}

// GetPermission 按 id 读取审批记录；不存在时返回 ErrNotFound。
func (r Reader) GetPermission(ctx context.Context, id string) (Permission, error) {
	row := r.q.QueryRowContext(ctx, `SELECT `+permissionColumns+` FROM permissions WHERE id = ?`, id)
	p, err := scanPermission(row)
	return p, notFound(err)
}

// PermissionQuery 是审批记录的筛选条件，空字段不参与筛选。
type PermissionQuery struct {
	SessionID string
	TurnID    string
	Status    string
}

// ListPermissions 按创建先后返回符合条件的审批记录。
func (r Reader) ListPermissions(ctx context.Context, q PermissionQuery) ([]Permission, error) {
	var where []string
	var args []any
	for _, f := range []struct{ col, val string }{{"session_id", q.SessionID}, {"turn_id", q.TurnID}, {"status", q.Status}} {
		if f.val != "" {
			where = append(where, f.col+" = ?")
			args = append(args, f.val)
		}
	}
	query := `SELECT ` + permissionColumns + ` FROM permissions`
	if len(where) > 0 {
		query += " WHERE " + strings.Join(where, " AND ")
	}
	rows, err := r.q.QueryContext(ctx, query+" ORDER BY created_at, id", args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Permission{}
	for rows.Next() {
		p, err := scanPermission(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

// CountPendingPermissions 返回会话里待审批的数量。
func (r Reader) CountPendingPermissions(ctx context.Context, sessionID string) (int, error) {
	var n int
	err := r.q.QueryRowContext(ctx, `SELECT count(*) FROM permissions WHERE status = 'pending' AND session_id = ?`,
		sessionID).Scan(&n)
	return n, err
}

// InsertPermission 插入一条审批记录。
func (t *Tx) InsertPermission(ctx context.Context, p Permission) error {
	_, err := t.tx.ExecContext(ctx, `INSERT INTO permissions (`+permissionColumns+`) VALUES (?,?,?,?,?,?,?,?,?,?,?)`,
		p.ID, p.SessionID, p.TurnID, string(p.ToolCallJSON), string(p.OptionsJSON), p.Status,
		nullString(p.DecisionOptionID), nullString(p.DecidedBy), FormatTime(p.CreatedAt), nullTime(p.ExpiresAt),
		nullTime(p.DecidedAt))
	return err
}

// UpdatePermission 按 id 更新审批的状态和决定；不存在时返回 ErrNotFound。
func (t *Tx) UpdatePermission(ctx context.Context, p Permission) error {
	res, err := t.tx.ExecContext(ctx, `UPDATE permissions SET status = ?, decision_option_id = ?, decided_by = ?,
		expires_at = ?, decided_at = ? WHERE id = ?`,
		p.Status, nullString(p.DecisionOptionID), nullString(p.DecidedBy), nullTime(p.ExpiresAt), nullTime(p.DecidedAt), p.ID)
	return affected(res, err)
}

// ExpirePendingPermissions 把全部 pending 的审批改为 expired，decided_by 记为 decidedBy，返回改动的行数
// （重启恢复和优雅退出用，decidedBy 为 shutdown）。
func (t *Tx) ExpirePendingPermissions(ctx context.Context, decidedBy string, now time.Time) (int64, error) {
	res, err := t.tx.ExecContext(ctx, `UPDATE permissions SET status = 'expired', decided_by = ?, decided_at = ?
		WHERE status = 'pending'`, decidedBy, FormatTime(now))
	if err != nil {
		return 0, err
	}
	return res.RowsAffected()
}
