package store

import (
	"context"
	"time"
)

// Process 是 processes 表的一行：某个会话当前的执行器进程，用来在重启后清理残留进程。
type Process struct {
	SessionID string
	PID       int
	PGID      int
	StartedAt time.Time
	// Command 是启动时的命令行（参数用空格连接）。
	Command string
}

// ListProcesses 返回全部进程记录。
func (r Reader) ListProcesses(ctx context.Context) ([]Process, error) {
	rows, err := r.q.QueryContext(ctx, `SELECT session_id, pid, pgid, started_at, command FROM processes ORDER BY session_id`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Process{}
	for rows.Next() {
		var p Process
		var startedAt string
		if err := rows.Scan(&p.SessionID, &p.PID, &p.PGID, &startedAt, &p.Command); err != nil {
			return nil, err
		}
		if p.StartedAt, err = ParseTime(startedAt); err != nil {
			return nil, err
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

// UpsertProcess 记录会话的执行器进程；同一会话只保留最新一条。
func (t *Tx) UpsertProcess(ctx context.Context, p Process) error {
	_, err := t.tx.ExecContext(ctx, `INSERT INTO processes (session_id, pid, pgid, started_at, command) VALUES (?,?,?,?,?)
		ON CONFLICT(session_id) DO UPDATE SET pid = excluded.pid, pgid = excluded.pgid,
		started_at = excluded.started_at, command = excluded.command`,
		p.SessionID, p.PID, p.PGID, FormatTime(p.StartedAt), p.Command)
	return err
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
