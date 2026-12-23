package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"time"
)

// Turn 是 turns 表的一行。ErrorJSON、UsageJSON 为 nil 表示 NULL。
type Turn struct {
	ID         string
	SessionID  string
	Index      int
	Prompt     string
	Status     string
	StopReason string
	ResultText string
	ErrorJSON  json.RawMessage
	UsageJSON  json.RawMessage
	CreatedAt  time.Time
	StartedAt  time.Time
	FinishedAt time.Time
}

const turnColumns = `id, session_id, idx, prompt, status, stop_reason, result_text, error_json, usage_json,
	created_at, started_at, finished_at`

func scanTurn(s scanner) (Turn, error) {
	var (
		out                              Turn
		stopReason, resultText           sql.NullString
		errorJSON, usageJSON             sql.NullString
		createdAt, startedAt, finishedAt sql.NullString
	)
	if err := s.Scan(&out.ID, &out.SessionID, &out.Index, &out.Prompt, &out.Status, &stopReason, &resultText,
		&errorJSON, &usageJSON, &createdAt, &startedAt, &finishedAt); err != nil {
		return Turn{}, err
	}
	out.StopReason, out.ResultText = stopReason.String, resultText.String
	if errorJSON.Valid {
		out.ErrorJSON = json.RawMessage(errorJSON.String)
	}
	if usageJSON.Valid {
		out.UsageJSON = json.RawMessage(usageJSON.String)
	}
	err := parseTimes([]*time.Time{&out.CreatedAt, &out.StartedAt, &out.FinishedAt}, []sql.NullString{createdAt, startedAt, finishedAt})
	return out, err
}

func scanTurns(rows *sql.Rows) ([]Turn, error) {
	defer rows.Close()
	out := []Turn{}
	for rows.Next() {
		t, err := scanTurn(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, t)
	}
	return out, rows.Err()
}

// GetTurn 按 id 读取轮次；不存在时返回 ErrNotFound。
func (r Reader) GetTurn(ctx context.Context, id string) (Turn, error) {
	row := r.q.QueryRowContext(ctx, `SELECT `+turnColumns+` FROM turns WHERE id = ?`, id)
	t, err := scanTurn(row)
	return t, notFound(err)
}

// ListTurns 返回会话最近的 limit 个轮次，按 idx 升序；limit 为 0 时返回全部。
func (r Reader) ListTurns(ctx context.Context, sessionID string, limit int) ([]Turn, error) {
	query := `SELECT ` + turnColumns + ` FROM turns WHERE session_id = ? ORDER BY idx DESC`
	args := []any{sessionID}
	if limit > 0 {
		query += " LIMIT ?"
		args = append(args, limit)
	}
	rows, err := r.q.QueryContext(ctx, `SELECT * FROM (`+query+`) ORDER BY idx ASC`, args...)
	if err != nil {
		return nil, err
	}
	return scanTurns(rows)
}

// ListTurnsByStatus 返回处于给定状态之一的全部轮次，按创建先后排序（重启后按原顺序重新排队用）。
func (r Reader) ListTurnsByStatus(ctx context.Context, statuses ...string) ([]Turn, error) {
	if len(statuses) == 0 {
		return []Turn{}, nil
	}
	rows, err := r.q.QueryContext(ctx, `SELECT `+turnColumns+` FROM turns WHERE status IN (`+placeholders(len(statuses))+`)
		ORDER BY created_at, session_id, idx`, stringArgs(statuses)...)
	if err != nil {
		return nil, err
	}
	return scanTurns(rows)
}

// CountTurns 返回会话的轮次数。
func (r Reader) CountTurns(ctx context.Context, sessionID string) (int, error) {
	var n int
	err := r.q.QueryRowContext(ctx, `SELECT count(*) FROM turns WHERE session_id = ?`, sessionID).Scan(&n)
	return n, err
}

// CountTurnsByStatus 返回处于给定状态之一的轮次数（不分会话），例如 status 命令显示运行中的轮次数。
func (r Reader) CountTurnsByStatus(ctx context.Context, statuses ...string) (int, error) {
	if len(statuses) == 0 {
		return 0, nil
	}
	var n int
	err := r.q.QueryRowContext(ctx, `SELECT count(*) FROM turns WHERE status IN (`+placeholders(len(statuses))+`)`,
		stringArgs(statuses)...).Scan(&n)
	return n, err
}

// InsertTurn 插入一个轮次。t.Index 为 0 时取该会话现有最大 idx 加 1（从 1 开始），返回实际使用的 idx。
func (t *Tx) InsertTurn(ctx context.Context, turn Turn) (int, error) {
	if turn.Index == 0 {
		if err := t.tx.QueryRowContext(ctx, `SELECT COALESCE(MAX(idx), 0) + 1 FROM turns WHERE session_id = ?`,
			turn.SessionID).Scan(&turn.Index); err != nil {
			return 0, err
		}
	}
	_, err := t.tx.ExecContext(ctx, `INSERT INTO turns (`+turnColumns+`) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)`,
		turn.ID, turn.SessionID, turn.Index, turn.Prompt, turn.Status, nullString(turn.StopReason),
		nullString(turn.ResultText), nullJSON(turn.ErrorJSON), nullJSON(turn.UsageJSON), FormatTime(turn.CreatedAt),
		nullTime(turn.StartedAt), nullTime(turn.FinishedAt))
	if err != nil {
		return 0, err
	}
	return turn.Index, nil
}

// UpdateTurn 按 id 更新轮次的状态、结果和时间列；不存在时返回 ErrNotFound。
func (t *Tx) UpdateTurn(ctx context.Context, turn Turn) error {
	res, err := t.tx.ExecContext(ctx, `UPDATE turns SET status = ?, stop_reason = ?, result_text = ?, error_json = ?,
		usage_json = ?, started_at = ?, finished_at = ? WHERE id = ?`,
		turn.Status, nullString(turn.StopReason), nullString(turn.ResultText), nullJSON(turn.ErrorJSON),
		nullJSON(turn.UsageJSON), nullTime(turn.StartedAt), nullTime(turn.FinishedAt), turn.ID)
	return affected(res, err)
}

// SetTurnStatus 把处于 from 中任一状态的轮次改为 to，并在 finished_at 为空时填上 now，返回改动的行数
// （重启恢复用，例如 running/awaiting_approval → interrupted）。
func (t *Tx) SetTurnStatus(ctx context.Context, to string, now time.Time, from ...string) (int64, error) {
	if len(from) == 0 {
		return 0, nil
	}
	args := append([]any{to, FormatTime(now)}, stringArgs(from)...)
	res, err := t.tx.ExecContext(ctx, `UPDATE turns SET status = ?, finished_at = COALESCE(finished_at, ?)
		WHERE status IN (`+placeholders(len(from))+`)`, args...)
	if err != nil {
		return 0, err
	}
	return res.RowsAffected()
}
