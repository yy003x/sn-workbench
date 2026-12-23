package store

import (
	"context"
	"database/sql"
	"errors"
	"time"
)

// Process 是 processes 表的一行：会话当前的执行器进程，或者一次能力探测启动的执行器进程。
// 用来在重启后清理残留进程。
type Process struct {
	// ID 是行号（ListProcesses 填写；写入时忽略）。
	ID int64
	// SessionID 是会话 id；探测进程为空。
	SessionID string
	// ProbeAgent 是探测进程所属的执行器 id；会话的执行器进程为空。
	ProbeAgent string
	PID        int
	PGID       int
	StartedAt  time.Time
	// Command 是启动时的命令行（参数用空格连接）。
	Command string
}

// ListProcesses 返回全部进程记录（按行号排序）。
func (r Reader) ListProcesses(ctx context.Context) ([]Process, error) {
	rows, err := r.q.QueryContext(ctx, `SELECT id, session_id, probe_agent, pid, pgid, started_at, command FROM processes ORDER BY id`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Process{}
	for rows.Next() {
		var p Process
		var sessionID, probeAgent sql.NullString
		var startedAt string
		if err := rows.Scan(&p.ID, &sessionID, &probeAgent, &p.PID, &p.PGID, &startedAt, &p.Command); err != nil {
			return nil, err
		}
		p.SessionID, p.ProbeAgent = sessionID.String, probeAgent.String
		if p.StartedAt, err = ParseTime(startedAt); err != nil {
			return nil, err
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

// UpsertProcess 记录会话的执行器进程；同一会话只保留最新一条。
func (t *Tx) UpsertProcess(ctx context.Context, p Process) error {
	if p.SessionID == "" {
		return errors.New("UpsertProcess 需要 SessionID")
	}
	_, err := t.tx.ExecContext(ctx, `INSERT INTO processes (session_id, pid, pgid, started_at, command) VALUES (?,?,?,?,?)
		ON CONFLICT(session_id) DO UPDATE SET pid = excluded.pid, pgid = excluded.pgid,
		started_at = excluded.started_at, command = excluded.command`,
		p.SessionID, p.PID, p.PGID, FormatTime(p.StartedAt), p.Command)
	return err
}

// InsertProbeProcess 记录能力探测启动的执行器进程（p.ProbeAgent 是执行器 id），返回行号；
// 探测结束后用 DeleteProcessRow 删除。
func (t *Tx) InsertProbeProcess(ctx context.Context, p Process) (int64, error) {
	if p.ProbeAgent == "" || p.SessionID != "" {
		return 0, errors.New("InsertProbeProcess 需要 ProbeAgent，并且不能有 SessionID")
	}
	res, err := t.tx.ExecContext(ctx, `INSERT INTO processes (probe_agent, pid, pgid, started_at, command) VALUES (?,?,?,?,?)`,
		p.ProbeAgent, p.PID, p.PGID, FormatTime(p.StartedAt), p.Command)
	if err != nil {
		return 0, err
	}
	return res.LastInsertId()
}

// DeleteProcess 删除会话的进程记录。pid 不为 0 时只在记录的 pid 相同时删除，避免误删新进程的记录。
func (t *Tx) DeleteProcess(ctx context.Context, sessionID string, pid int) error {
	if pid == 0 {
		_, err := t.tx.ExecContext(ctx, `DELETE FROM processes WHERE session_id = ?`, sessionID)
		return err
	}
	_, err := t.tx.ExecContext(ctx, `DELETE FROM processes WHERE session_id = ? AND pid = ?`, sessionID, pid)
	return err
}

// DeleteProcessRow 按行号删除进程记录，只在记录的 pid 仍是 pid 时删除（会话的行会被 UpsertProcess 原地更新）。
func (t *Tx) DeleteProcessRow(ctx context.Context, id int64, pid int) error {
	_, err := t.tx.ExecContext(ctx, `DELETE FROM processes WHERE id = ? AND pid = ?`, id, pid)
	return err
}
