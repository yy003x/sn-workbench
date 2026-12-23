package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"strings"
	"time"
)

// Event 是 events 表的一行。Seq 由数据库分配，全局递增。
type Event struct {
	Seq       int64
	SessionID string
	// TurnID 为空表示和具体轮次无关（NULL）。
	TurnID    string
	Type      string
	Data      json.RawMessage
	CreatedAt time.Time
}

// MaxEventPage 是一次最多读取的事件数。
const MaxEventPage = 1000

// EventQuery 是事件的查询条件。
type EventQuery struct {
	// SessionID 为空时查询全部会话。
	SessionID string
	// TurnID 不为空时只查询这个轮次的事件。
	TurnID string
	// After 只返回 seq 大于它的事件。
	After int64
	// Limit 为 0 时取 200，最大 MaxEventPage。
	Limit int
}

// ListEvents 按 seq 升序返回符合条件的事件。
func (r Reader) ListEvents(ctx context.Context, q EventQuery) ([]Event, error) {
	limit := q.Limit
	if limit <= 0 {
		limit = 200
	}
	limit = min(limit, MaxEventPage)
	where := []string{"seq > ?"}
	args := []any{q.After}
	if q.SessionID != "" {
		where = append(where, "session_id = ?")
		args = append(args, q.SessionID)
	}
	if q.TurnID != "" {
		where = append(where, "turn_id = ?")
		args = append(args, q.TurnID)
	}
	args = append(args, limit)
	rows, err := r.q.QueryContext(ctx, `SELECT seq, session_id, turn_id, type, data_json, created_at FROM events
		WHERE `+strings.Join(where, " AND ")+` ORDER BY seq LIMIT ?`, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Event{}
	for rows.Next() {
		var (
			ev        Event
			turnID    sql.NullString
			data      string
			createdAt string
		)
		if err := rows.Scan(&ev.Seq, &ev.SessionID, &turnID, &ev.Type, &data, &createdAt); err != nil {
			return nil, err
		}
		ev.TurnID, ev.Data = turnID.String, json.RawMessage(data)
		if ev.CreatedAt, err = ParseTime(createdAt); err != nil {
			return nil, err
		}
		out = append(out, ev)
	}
	return out, rows.Err()
}

// LastEventSeq 返回最大的 seq；sessionID 不为空时只看这个会话。没有事件时返回 0。
func (r Reader) LastEventSeq(ctx context.Context, sessionID string) (int64, error) {
	var seq sql.NullInt64
	var err error
	if sessionID == "" {
		err = r.q.QueryRowContext(ctx, `SELECT MAX(seq) FROM events`).Scan(&seq)
	} else {
		err = r.q.QueryRowContext(ctx, `SELECT MAX(seq) FROM events WHERE session_id = ?`, sessionID).Scan(&seq)
	}
	return seq.Int64, err
}

// AppendEvents 在当前事务里依次插入事件，并把数据库分配的 seq 写回 evs[i].Seq。
//
// 只供 events.Bus 的写入协程调用：所有事件都经同一个协程写入并推送，推送顺序才和 seq 一致。
func (t *Tx) AppendEvents(ctx context.Context, evs []Event) error {
	if len(evs) == 0 {
		return nil
	}
	stmt, err := t.tx.PrepareContext(ctx, `INSERT INTO events (session_id, turn_id, type, data_json, created_at)
		VALUES (?, ?, ?, ?, ?) RETURNING seq`)
	if err != nil {
		return err
	}
	defer stmt.Close()
	for i := range evs {
		ev := &evs[i]
		if ev.SessionID == "" || ev.Type == "" {
			return errors.New("事件缺少 session_id 或 type")
		}
		data := ev.Data
		if len(data) == 0 {
			data = json.RawMessage("{}")
		}
		if err := stmt.QueryRowContext(ctx, ev.SessionID, nullString(ev.TurnID), ev.Type, string(data),
			FormatTime(ev.CreatedAt)).Scan(&ev.Seq); err != nil {
			return err
		}
	}
	return nil
}
