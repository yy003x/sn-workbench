package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

func openTemp(t *testing.T) *DB {
	t.Helper()
	db, err := Open(context.Background(), filepath.Join(t.TempDir(), "workbench.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { db.Close() })
	return db
}

func mustWrite(t *testing.T, db *DB, fn func(tx *Tx) error) {
	t.Helper()
	if err := db.Write(context.Background(), fn); err != nil {
		t.Fatal(err)
	}
}

func addSession(t *testing.T, db *DB, id string, updated time.Time) Session {
	t.Helper()
	s := Session{ID: id, AgentID: "mock", Workspace: "/w", Mode: "read-only", Status: "ready", CreatedAt: updated, UpdatedAt: updated}
	mustWrite(t, db, func(tx *Tx) error { return tx.InsertSession(context.Background(), s) })
	return s
}

func TestMigrationCreatesSchema(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "workbench.db")
	db, err := Open(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	ms, err := loadMigrations()
	if err != nil {
		t.Fatal(err)
	}
	v, err := db.UserVersion(ctx)
	if err != nil || v != len(ms) || SchemaVersion() != len(ms) {
		t.Fatalf("user_version = %d (%v)，SchemaVersion = %d，都应为迁移脚本的个数 %d", v, err, SchemaVersion(), len(ms))
	}
	for _, table := range []string{"sessions", "turns", "events", "permissions", "agent_probes", "processes"} {
		var name string
		if err := db.r.QueryRowContext(ctx, `SELECT name FROM sqlite_master WHERE type='table' AND name=?`, table).Scan(&name); err != nil {
			t.Errorf("缺少表 %s：%v", table, err)
		}
	}
	for _, index := range []string{"sessions_updated", "turns_status", "events_session_seq", "permissions_pending"} {
		var name string
		if err := db.r.QueryRowContext(ctx, `SELECT name FROM sqlite_master WHERE type='index' AND name=?`, index).Scan(&name); err != nil {
			t.Errorf("缺少索引 %s：%v", index, err)
		}
	}
	var mode string
	if err := db.w.QueryRowContext(ctx, `PRAGMA journal_mode`).Scan(&mode); err != nil || mode != "wal" {
		t.Errorf("journal_mode = %q (%v)，应为 wal", mode, err)
	}
	var fk, busy int
	db.w.QueryRowContext(ctx, `PRAGMA foreign_keys`).Scan(&fk)
	db.w.QueryRowContext(ctx, `PRAGMA busy_timeout`).Scan(&busy)
	if fk != 1 || busy != 5000 {
		t.Errorf("foreign_keys = %d，busy_timeout = %d", fk, busy)
	}
	fi, err := os.Stat(path)
	if err != nil || fi.Mode().Perm() != 0o600 {
		t.Errorf("数据库文件权限应为 0600：%v %v", fi.Mode().Perm(), err)
	}
	db.Close()

	// 再次打开不会重复执行迁移。
	db2, err := Open(ctx, path)
	if err != nil {
		t.Fatalf("重新打开失败：%v", err)
	}
	defer db2.Close()
	if v, _ := db2.UserVersion(ctx); v != SchemaVersion() {
		t.Errorf("重新打开后 user_version = %d", v)
	}
}

func TestRejectsNewerSchema(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "workbench.db")
	db, err := Open(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.w.ExecContext(ctx, `PRAGMA user_version = 99`); err != nil {
		t.Fatal(err)
	}
	db.Close()
	if _, err := Open(ctx, path); err == nil {
		t.Fatal("结构版本比程序新时应拒绝打开")
	}
}

func TestReaderIsReadOnly(t *testing.T) {
	db := openTemp(t)
	_, err := db.r.ExecContext(context.Background(), `INSERT INTO agent_probes (agent_id, probed_at, available) VALUES ('x', 'now', 1)`)
	if err == nil {
		t.Fatal("只读连接池不应能写入")
	}
}

func TestEventSeqIsGlobalAndIncreasing(t *testing.T) {
	ctx := context.Background()
	db := openTemp(t)
	now := Now()
	addSession(t, db, "ses_a", now)
	addSession(t, db, "ses_b", now)

	var all []Event
	for batch := range 3 {
		evs := []Event{
			{SessionID: "ses_a", Type: "turn.queued", Data: json.RawMessage(`{"n":1}`), CreatedAt: now},
			{SessionID: "ses_b", TurnID: "trn_1", Type: "agent.update", CreatedAt: now},
			{SessionID: "ses_a", Type: "session.status", Data: json.RawMessage(fmt.Sprintf(`{"batch":%d}`, batch)), CreatedAt: now},
		}
		mustWrite(t, db, func(tx *Tx) error { return tx.AppendEvents(ctx, evs) })
		all = append(all, evs...)
	}
	for i, ev := range all {
		if ev.Seq != int64(i+1) {
			t.Fatalf("第 %d 个事件的 seq = %d，应为 %d", i, ev.Seq, i+1)
		}
	}
	got, err := db.ListEvents(ctx, EventQuery{SessionID: "ses_a", After: 2})
	if err != nil {
		t.Fatal(err)
	}
	var seqs []int64
	for _, ev := range got {
		seqs = append(seqs, ev.Seq)
	}
	if fmt.Sprint(seqs) != "[3 4 6 7 9]" {
		t.Errorf("ses_a 在 seq 2 之后的事件 = %v", seqs)
	}
	if string(got[0].Data) != `{"batch":0}` || got[0].TurnID != "" {
		t.Errorf("事件内容不对：%+v", got[0])
	}
	got, _ = db.ListEvents(ctx, EventQuery{SessionID: "ses_b", TurnID: "trn_1"})
	if len(got) != 3 || got[0].TurnID != "trn_1" || string(got[0].Data) != "{}" {
		t.Errorf("按轮次筛选的结果不对：%+v", got)
	}
	got, _ = db.ListEvents(ctx, EventQuery{After: 7, Limit: 1})
	if len(got) != 1 || got[0].Seq != 8 {
		t.Errorf("全部会话 + limit 的结果不对：%+v", got)
	}
	if last, _ := db.LastEventSeq(ctx, ""); last != 9 {
		t.Errorf("LastEventSeq = %d", last)
	}
	if last, _ := db.LastEventSeq(ctx, "ses_b"); last != 8 {
		t.Errorf("LastEventSeq(ses_b) = %d", last)
	}
	// 外键：不存在的会话不能写事件；失败的批次整体回滚，不占用 seq。
	err = db.Write(ctx, func(tx *Tx) error {
		return tx.AppendEvents(ctx, []Event{{SessionID: "ses_a", Type: "x", CreatedAt: now}, {SessionID: "ses_missing", Type: "x", CreatedAt: now}})
	})
	if err == nil {
		t.Fatal("外键约束应拒绝不存在的会话")
	}
	evs := []Event{{SessionID: "ses_a", Type: "x", CreatedAt: now}}
	mustWrite(t, db, func(tx *Tx) error { return tx.AppendEvents(ctx, evs) })
	if evs[0].Seq != 10 {
		t.Errorf("回滚后下一个 seq = %d，应为 10", evs[0].Seq)
	}
}

func TestSessionTurnPermissionRoundTrip(t *testing.T) {
	ctx := context.Background()
	db := openTemp(t)
	now := Now()
	s := Session{ID: "ses_1", AgentID: "mock", Workspace: "/w", Mode: "ask", Model: "m", Status: "starting", CreatedAt: now, UpdatedAt: now}
	mustWrite(t, db, func(tx *Tx) error { return tx.InsertSession(ctx, s) })
	got, err := db.GetSession(ctx, "ses_1")
	if err != nil || got != s {
		t.Fatalf("GetSession = %+v, %v；应为 %+v", got, err, s)
	}
	s.Status, s.ACPSessionID, s.Title, s.ClosedAt = "closed", "acp-1", "标题", now.Add(time.Second)
	mustWrite(t, db, func(tx *Tx) error { return tx.UpdateSession(ctx, s) })
	if got, _ := db.GetSession(ctx, "ses_1"); got != s {
		t.Errorf("更新后 = %+v", got)
	}
	if _, err := db.GetSession(ctx, "nope"); !errors.Is(err, ErrNotFound) {
		t.Errorf("不存在的会话应返回 ErrNotFound，得到 %v", err)
	}
	err = db.Write(ctx, func(tx *Tx) error { return tx.UpdateSession(ctx, Session{ID: "nope", UpdatedAt: now}) })
	if !errors.Is(err, ErrNotFound) {
		t.Errorf("更新不存在的会话应返回 ErrNotFound，得到 %v", err)
	}

	var idx1, idx2 int
	mustWrite(t, db, func(tx *Tx) error {
		var err error
		if idx1, err = tx.InsertTurn(ctx, Turn{ID: "trn_1", SessionID: "ses_1", Prompt: "p1", Status: "queued", CreatedAt: now}); err != nil {
			return err
		}
		idx2, err = tx.InsertTurn(ctx, Turn{ID: "trn_2", SessionID: "ses_1", Prompt: "p2", Status: "queued", CreatedAt: now})
		return err
	})
	if idx1 != 1 || idx2 != 2 {
		t.Errorf("idx = %d, %d，应为 1, 2", idx1, idx2)
	}
	turn, _ := db.GetTurn(ctx, "trn_1")
	turn.Status, turn.StartedAt, turn.FinishedAt = "succeeded", now, now.Add(time.Second)
	turn.ResultText, turn.StopReason, turn.UsageJSON = "完成", "end_turn", json.RawMessage(`{"input_tokens":3}`)
	mustWrite(t, db, func(tx *Tx) error { return tx.UpdateTurn(ctx, turn) })
	if got, _ := db.GetTurn(ctx, "trn_1"); got.ResultText != "完成" || string(got.UsageJSON) != `{"input_tokens":3}` ||
		got.ErrorJSON != nil || !got.FinishedAt.Equal(turn.FinishedAt) || got.Index != 1 {
		t.Errorf("轮次往返不一致：%+v", got)
	}
	turns, _ := db.ListTurns(ctx, "ses_1", 1)
	if len(turns) != 1 || turns[0].ID != "trn_2" {
		t.Errorf("最近 1 轮应为 trn_2：%+v", turns)
	}
	if n, _ := db.CountTurns(ctx, "ses_1"); n != 2 {
		t.Errorf("CountTurns = %d", n)
	}

	p := Permission{ID: "prm_1", SessionID: "ses_1", TurnID: "trn_2", ToolCallJSON: json.RawMessage(`{"kind":"edit"}`),
		OptionsJSON: json.RawMessage(`[{"optionId":"a","kind":"allow_once"}]`), Status: "pending", CreatedAt: now, ExpiresAt: now.Add(time.Minute)}
	mustWrite(t, db, func(tx *Tx) error { return tx.InsertPermission(ctx, p) })
	if n, _ := db.CountPendingPermissions(ctx, "ses_1"); n != 1 {
		t.Errorf("待审批数量 = %d", n)
	}
	p.Status, p.DecisionOptionID, p.DecidedBy, p.DecidedAt = "resolved", "a", "user", now
	mustWrite(t, db, func(tx *Tx) error { return tx.UpdatePermission(ctx, p) })
	if got, _ := db.GetPermission(ctx, "prm_1"); got.Status != "resolved" || got.DecidedBy != "user" || string(got.ToolCallJSON) != `{"kind":"edit"}` {
		t.Errorf("审批往返不一致：%+v", got)
	}
	if list, _ := db.ListPermissions(ctx, PermissionQuery{SessionID: "ses_1", Status: "resolved"}); len(list) != 1 {
		t.Errorf("ListPermissions = %+v", list)
	}
	// 外键：审批必须指向存在的轮次。
	err = db.Write(ctx, func(tx *Tx) error {
		return tx.InsertPermission(ctx, Permission{ID: "prm_x", SessionID: "ses_1", TurnID: "trn_missing", ToolCallJSON: json.RawMessage(`{}`), OptionsJSON: json.RawMessage(`[]`), Status: "pending", CreatedAt: now})
	})
	if err == nil {
		t.Error("外键约束应拒绝不存在的轮次")
	}
}

// DeleteSession 删除会话和它的轮次、事件、审批记录、进程记录，别的会话不受影响。
func TestDeleteSession(t *testing.T) {
	ctx := context.Background()
	db := openTemp(t)
	now := Now()
	for _, id := range []string{"ses_a", "ses_b"} {
		addSession(t, db, id, now)
		mustWrite(t, db, func(tx *Tx) error {
			if _, err := tx.InsertTurn(ctx, Turn{ID: "trn_" + id, SessionID: id, Prompt: "p", Status: "succeeded", CreatedAt: now}); err != nil {
				return err
			}
			if err := tx.InsertPermission(ctx, Permission{ID: "prm_" + id, SessionID: id, TurnID: "trn_" + id,
				ToolCallJSON: json.RawMessage(`{}`), OptionsJSON: json.RawMessage(`[]`), Status: "resolved", CreatedAt: now}); err != nil {
				return err
			}
			if err := tx.UpsertProcess(ctx, Process{SessionID: id, PID: 1, PGID: 1, StartedAt: now, Command: "x"}); err != nil {
				return err
			}
			return tx.AppendEvents(ctx, []Event{{SessionID: id, TurnID: "trn_" + id, Type: "turn.finished", Data: json.RawMessage(`{}`), CreatedAt: now}})
		})
	}
	mustWrite(t, db, func(tx *Tx) error { return tx.DeleteSession(ctx, "ses_a") })

	if _, err := db.GetSession(ctx, "ses_a"); !errors.Is(err, ErrNotFound) {
		t.Errorf("会话应已删除：%v", err)
	}
	if _, err := db.GetTurn(ctx, "trn_ses_a"); !errors.Is(err, ErrNotFound) {
		t.Errorf("轮次应已删除：%v", err)
	}
	if _, err := db.GetPermission(ctx, "prm_ses_a"); !errors.Is(err, ErrNotFound) {
		t.Errorf("审批记录应已删除：%v", err)
	}
	if evs, _ := db.ListEvents(ctx, EventQuery{SessionID: "ses_a", Limit: 10}); len(evs) != 0 {
		t.Errorf("事件应已删除：%+v", evs)
	}
	procs, _ := db.ListProcesses(ctx)
	if len(procs) != 1 || procs[0].SessionID != "ses_b" {
		t.Errorf("只应剩 ses_b 的进程记录：%+v", procs)
	}
	if _, err := db.GetSession(ctx, "ses_b"); err != nil {
		t.Errorf("别的会话不应受影响：%v", err)
	}
	if evs, _ := db.ListEvents(ctx, EventQuery{SessionID: "ses_b", Limit: 10}); len(evs) != 1 {
		t.Errorf("别的会话的事件不应受影响：%+v", evs)
	}
	err := db.Write(ctx, func(tx *Tx) error { return tx.DeleteSession(ctx, "ses_a") })
	if !errors.Is(err, ErrNotFound) {
		t.Errorf("删除不存在的会话应返回 ErrNotFound，得到 %v", err)
	}
}

func TestRecoveryHelpers(t *testing.T) {
	ctx := context.Background()
	db := openTemp(t)
	now := Now()
	for i, status := range []string{"busy", "ready", "detached", "closed"} {
		s := addSession(t, db, fmt.Sprintf("ses_%d", i), now)
		mustWrite(t, db, func(tx *Tx) error {
			s.Status = status
			return tx.UpdateSession(ctx, s)
		})
	}
	mustWrite(t, db, func(tx *Tx) error {
		for i, st := range []string{"running", "awaiting_approval", "queued", "succeeded"} {
			if _, err := tx.InsertTurn(ctx, Turn{ID: fmt.Sprintf("trn_%d", i), SessionID: "ses_0", Prompt: "p", Status: st, CreatedAt: now.Add(time.Duration(i) * time.Millisecond)}); err != nil {
				return err
			}
		}
		return tx.InsertPermission(ctx, Permission{ID: "prm_1", SessionID: "ses_0", TurnID: "trn_1", ToolCallJSON: json.RawMessage(`{}`), OptionsJSON: json.RawMessage(`[]`), Status: "pending", CreatedAt: now})
	})
	if n, _ := db.CountTurnsByStatus(ctx, "running", "awaiting_approval"); n != 2 {
		t.Errorf("运行中的轮次 = %d", n)
	}
	mustWrite(t, db, func(tx *Tx) error {
		if n, err := tx.SetTurnStatus(ctx, "interrupted", now, "running", "awaiting_approval"); err != nil || n != 2 {
			return fmt.Errorf("SetTurnStatus = %d, %v", n, err)
		}
		if n, err := tx.ExpirePendingPermissions(ctx, "shutdown", now); err != nil || n != 1 {
			return fmt.Errorf("ExpirePendingPermissions = %d, %v", n, err)
		}
		if n, err := tx.SetSessionStatus(ctx, "detached", now, "starting", "ready", "busy"); err != nil || n != 2 {
			return fmt.Errorf("SetSessionStatus = %d, %v", n, err)
		}
		return nil
	})
	queued, _ := db.ListTurnsByStatus(ctx, "queued")
	if len(queued) != 1 || queued[0].ID != "trn_2" {
		t.Errorf("排队中的轮次 = %+v", queued)
	}
	detached, _ := db.ListSessionsByStatus(ctx, "detached")
	if len(detached) != 3 {
		t.Errorf("detached 会话数 = %d", len(detached))
	}
	if p, _ := db.GetPermission(ctx, "prm_1"); p.Status != "expired" || p.DecidedBy != "shutdown" {
		t.Errorf("审批应变为 expired/shutdown：%+v", p)
	}
}

func TestListSessionsPagination(t *testing.T) {
	ctx := context.Background()
	db := openTemp(t)
	base := Now()
	for i := range 5 {
		s := addSession(t, db, fmt.Sprintf("ses_%d", i), base.Add(time.Duration(i)*time.Second))
		if i == 3 {
			mustWrite(t, db, func(tx *Tx) error {
				s.AgentID = "other" // agent_id 不可变，UpdateSession 不会改它
				s.Status = "closed"
				return tx.UpdateSession(ctx, s)
			})
		}
	}
	// 两个会话的 updated_at 相同时按 id 倒序。
	addSession(t, db, "ses_5", base.Add(4*time.Second))

	var ids []string
	cursor := ""
	for {
		page, next, err := db.ListSessions(ctx, SessionQuery{Limit: 2, Cursor: cursor})
		if err != nil {
			t.Fatal(err)
		}
		for _, s := range page {
			ids = append(ids, s.ID)
		}
		if next == "" {
			break
		}
		cursor = next
	}
	if fmt.Sprint(ids) != "[ses_5 ses_4 ses_3 ses_2 ses_1 ses_0]" {
		t.Errorf("分页顺序 = %v", ids)
	}
	closed, _, _ := db.ListSessions(ctx, SessionQuery{Status: "closed"})
	if len(closed) != 1 || closed[0].ID != "ses_3" || closed[0].AgentID != "mock" {
		t.Errorf("按状态筛选 = %+v", closed)
	}
	if _, _, err := db.ListSessions(ctx, SessionQuery{Cursor: "!!"}); !errors.Is(err, ErrBadCursor) {
		t.Errorf("无效游标应返回 ErrBadCursor，得到 %v", err)
	}
}

func TestProbesAndProcesses(t *testing.T) {
	ctx := context.Background()
	db := openTemp(t)
	now := Now()
	p := AgentProbe{AgentID: "mock", ProbedAt: now, Available: true, CapabilitiesJSON: json.RawMessage(`{"load_session":true}`)}
	mustWrite(t, db, func(tx *Tx) error { return tx.UpsertAgentProbe(ctx, p) })
	p.Available, p.UnavailableReason, p.CapabilitiesJSON = false, "missing", nil
	mustWrite(t, db, func(tx *Tx) error { return tx.UpsertAgentProbe(ctx, p) })
	got, err := db.GetAgentProbe(ctx, "mock")
	if err != nil || got.Available || got.UnavailableReason != "missing" || got.CapabilitiesJSON != nil {
		t.Errorf("探测结果覆盖不对：%+v %v", got, err)
	}
	if list, _ := db.ListAgentProbes(ctx); len(list) != 1 {
		t.Errorf("ListAgentProbes = %+v", list)
	}

	addSession(t, db, "ses_p", now)
	proc := Process{SessionID: "ses_p", PID: 100, PGID: 100, StartedAt: now, Command: "node /x/main.js"}
	mustWrite(t, db, func(tx *Tx) error { return tx.UpsertProcess(ctx, proc) })
	procs, _ := db.ListProcesses(ctx)
	if len(procs) != 1 || procs[0].ID == 0 {
		t.Fatalf("ListProcesses = %+v", procs)
	}
	sessionRow := procs[0].ID
	if procs[0].ID = 0; procs[0] != proc {
		t.Errorf("ListProcesses = %+v", procs)
	}
	// 同一会话再记录一次：原地更新（行号不变）。
	proc.PID, proc.PGID = 101, 101
	mustWrite(t, db, func(tx *Tx) error { return tx.UpsertProcess(ctx, proc) })
	if procs, _ := db.ListProcesses(ctx); len(procs) != 1 || procs[0].ID != sessionRow || procs[0].PID != 101 {
		t.Errorf("UpsertProcess 应原地更新：%+v", procs)
	}
	mustWrite(t, db, func(tx *Tx) error { return tx.DeleteProcess(ctx, "ses_p", 999) })
	if procs, _ := db.ListProcesses(ctx); len(procs) != 1 {
		t.Error("pid 不符时不应删除进程记录")
	}
	mustWrite(t, db, func(tx *Tx) error { return tx.DeleteProcess(ctx, "ses_p", 101) })
	if procs, _ := db.ListProcesses(ctx); len(procs) != 0 {
		t.Error("进程记录应被删除")
	}

	// 探测进程：没有会话，记执行器 id；同一个执行器可以有多行；按行号和 pid 删除。
	var rows []int64
	for _, pid := range []int{200, 201} {
		p := Process{ProbeAgent: "mock", PID: pid, PGID: pid, StartedAt: now, Command: "node /x/main.js"}
		mustWrite(t, db, func(tx *Tx) error {
			id, err := tx.InsertProbeProcess(ctx, p)
			rows = append(rows, id)
			return err
		})
	}
	procs, _ = db.ListProcesses(ctx)
	if len(procs) != 2 || procs[0].ID != rows[0] || procs[0].SessionID != "" || procs[0].ProbeAgent != "mock" || procs[1].PID != 201 {
		t.Errorf("探测进程的记录 = %+v", procs)
	}
	mustWrite(t, db, func(tx *Tx) error { return tx.DeleteProcessRow(ctx, rows[0], 999) })
	if procs, _ := db.ListProcesses(ctx); len(procs) != 2 {
		t.Error("pid 不符时不应删除探测进程的记录")
	}
	mustWrite(t, db, func(tx *Tx) error { return tx.DeleteProcessRow(ctx, rows[0], 200) })
	if procs, _ := db.ListProcesses(ctx); len(procs) != 1 || procs[0].ID != rows[1] {
		t.Errorf("应只剩第二个探测进程的记录：%+v", procs)
	}
	err = db.Write(ctx, func(tx *Tx) error {
		_, err := tx.InsertProbeProcess(ctx, Process{SessionID: "ses_p", ProbeAgent: "mock", PID: 1, PGID: 1, StartedAt: now, Command: "x"})
		return err
	})
	if err == nil {
		t.Error("探测进程的记录不能同时有 SessionID")
	}
	if err := db.Write(ctx, func(tx *Tx) error {
		return tx.UpsertProcess(ctx, Process{PID: 1, PGID: 1, StartedAt: now, Command: "x"})
	}); err == nil {
		t.Error("会话的进程记录需要 SessionID")
	}
}

// 旧版本（只执行过 0001）的数据库升级后，processes 里会话的记录保留，并且可以记录探测进程。
func TestMigrationKeepsProcessRows(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "workbench.db")
	ms, err := loadMigrations()
	if err != nil {
		t.Fatal(err)
	}
	raw, err := sql.Open("sqlite", dsn(path))
	if err != nil {
		t.Fatal(err)
	}
	now := FormatTime(Now())
	for _, stmt := range []string{
		ms[0].sql,
		`PRAGMA user_version = 1`,
		`INSERT INTO sessions (id, agent_id, workspace, mode, status, created_at, updated_at) VALUES ('ses_old', 'mock', '/w', 'read-only', 'busy', '` + now + `', '` + now + `')`,
		`INSERT INTO processes (session_id, pid, pgid, started_at, command) VALUES ('ses_old', 42, 42, '` + now + `', 'node old.js')`,
	} {
		if _, err := raw.ExecContext(ctx, stmt); err != nil {
			t.Fatal(err)
		}
	}
	raw.Close()

	db, err := Open(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if v, _ := db.UserVersion(ctx); v != SchemaVersion() {
		t.Errorf("升级后 user_version = %d", v)
	}
	procs, err := db.ListProcesses(ctx)
	if err != nil || len(procs) != 1 || procs[0].SessionID != "ses_old" || procs[0].ProbeAgent != "" || procs[0].PID != 42 || procs[0].Command != "node old.js" {
		t.Fatalf("升级后的进程记录 = %+v %v", procs, err)
	}
	mustWrite(t, db, func(tx *Tx) error {
		_, err := tx.InsertProbeProcess(ctx, Process{ProbeAgent: "mock", PID: 43, PGID: 43, StartedAt: Now(), Command: "node probe.js"})
		return err
	})
	mustWrite(t, db, func(tx *Tx) error {
		return tx.UpsertProcess(ctx, Process{SessionID: "ses_old", PID: 44, PGID: 44, StartedAt: Now(), Command: "node new.js"})
	})
	if procs, _ := db.ListProcesses(ctx); len(procs) != 2 || procs[0].PID != 44 || procs[1].ProbeAgent != "mock" {
		t.Errorf("升级后写入 = %+v", procs)
	}
}

func TestConcurrentWritesAreSerialized(t *testing.T) {
	ctx := context.Background()
	db := openTemp(t)
	now := Now()
	addSession(t, db, "ses_c", now)
	var wg sync.WaitGroup
	errs := make(chan error, 40)
	for i := range 40 {
		wg.Go(func() {
			errs <- db.Write(ctx, func(tx *Tx) error {
				_, err := tx.InsertTurn(ctx, Turn{ID: fmt.Sprintf("trn_%02d", i), SessionID: "ses_c", Prompt: "p", Status: "queued", CreatedAt: now})
				return err
			})
		})
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatalf("并发写入失败：%v", err)
		}
	}
	turns, _ := db.ListTurns(ctx, "ses_c", 0)
	if len(turns) != 40 || turns[39].Index != 40 {
		t.Errorf("并发插入后 idx 应连续：共 %d 个，最后 idx=%d", len(turns), turns[len(turns)-1].Index)
	}
}

func TestOpenReadOnly(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "workbench.db")
	if _, err := OpenReadOnly(ctx, path); err == nil {
		t.Fatal("文件不存在时 OpenReadOnly 应失败，而不是创建它")
	}
	db, err := Open(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	ro, err := OpenReadOnly(ctx, path)
	if err != nil {
		t.Fatal(err)
	}
	defer ro.Close()
	if n, err := ro.CountTurnsByStatus(ctx, "running"); err != nil || n != 0 {
		t.Errorf("只读查询 = %d, %v", n, err)
	}
	if err := ro.Write(ctx, func(*Tx) error { return nil }); err == nil {
		t.Error("只读打开时 Write 应报错")
	}
}

func TestPathWithSpecialCharacters(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "a b?c#d%e")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	db, err := Open(context.Background(), filepath.Join(dir, "workbench.db"))
	if err != nil {
		t.Fatalf("路径含特殊字符时打开失败：%v", err)
	}
	db.Close()
	if _, err := os.Stat(filepath.Join(dir, "workbench.db")); err != nil {
		t.Errorf("数据库文件应建在原路径：%v", err)
	}
}
