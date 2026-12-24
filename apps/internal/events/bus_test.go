package events

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"sn-workbench/apps/internal/store"
)

func newBus(t *testing.T, opts Options, sessions ...string) (*Bus, *store.DB) {
	t.Helper()
	ctx := context.Background()
	db, err := store.Open(ctx, filepath.Join(t.TempDir(), "workbench.db"))
	if err != nil {
		t.Fatal(err)
	}
	now := store.Now()
	for _, id := range sessions {
		if err := db.Write(ctx, func(tx *store.Tx) error {
			return tx.InsertSession(ctx, store.Session{ID: id, AgentID: "mock", Workspace: "/w", Mode: "read-only", Status: "ready", CreatedAt: now, UpdatedAt: now})
		}); err != nil {
			t.Fatal(err)
		}
	}
	bus := NewBus(db, opts)
	t.Cleanup(func() {
		bus.Close(context.Background())
		db.Close()
	})
	return bus, db
}

func mustEvent(t *testing.T, session, turn, typ string, data any) Event {
	t.Helper()
	ev, err := New(session, turn, typ, data)
	if err != nil {
		t.Fatal(err)
	}
	return ev
}

func TestPublishCommitsInOrderAndNotifies(t *testing.T) {
	// 缓冲区装得下全部事件；缓冲区满时断开订阅的行为见 TestStreamNoLossNoDuplicates。
	bus, db := newBus(t, Options{SubscriberBuffer: 1024}, "ses_a")
	ctx := context.Background()
	sub := bus.Subscribe(Filter{SessionID: "ses_a"})
	defer sub.Close()

	const n = 450 // 超过一批 200 条，会分多批写入
	for i := range n {
		if err := bus.Publish(mustEvent(t, "ses_a", "", AgentUpdate, map[string]int{"i": i})); err != nil {
			t.Fatal(err)
		}
	}
	if err := bus.Flush(ctx); err != nil {
		t.Fatal(err)
	}
	stored, err := db.ListEvents(ctx, store.EventQuery{SessionID: "ses_a", Limit: 1000})
	if err != nil || len(stored) != n {
		t.Fatalf("库里有 %d 条事件（%v），应为 %d", len(stored), err, n)
	}
	for i, ev := range stored {
		var d struct{ I int }
		json.Unmarshal(ev.Data, &d)
		if ev.Seq != int64(i+1) || d.I != i {
			t.Fatalf("第 %d 条：seq=%d data=%s", i, ev.Seq, ev.Data)
		}
	}
	for i := range n {
		select {
		case ev := <-sub.Events():
			if ev.Seq != int64(i+1) {
				t.Fatalf("推送顺序错误：第 %d 条 seq=%d", i, ev.Seq)
			}
		case <-time.After(5 * time.Second):
			t.Fatalf("只收到 %d 条推送", i)
		}
	}
}

func TestPublishSyncReturnsSeqImmediately(t *testing.T) {
	bus, _ := newBus(t, Options{FlushInterval: time.Hour}, "ses_a")
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	// 先交一条异步事件，它必须在同步事件之前写入。
	if err := bus.Publish(mustEvent(t, "ses_a", "", SessionCreated, nil)); err != nil {
		t.Fatal(err)
	}
	ev, err := bus.PublishSync(ctx, mustEvent(t, "ses_a", "trn_1", TurnQueued, map[string]string{"turn_id": "trn_1"}))
	if err != nil {
		t.Fatal(err)
	}
	if ev.Seq != 2 || ev.TurnID != "trn_1" {
		t.Errorf("PublishSync 返回 %+v，seq 应为 2", ev)
	}
}

func TestFlushIntervalBoundsLatency(t *testing.T) {
	bus, _ := newBus(t, Options{FlushInterval: 20 * time.Millisecond}, "ses_a")
	sub := bus.Subscribe(Filter{})
	defer sub.Close()
	start := time.Now()
	if err := bus.Publish(mustEvent(t, "ses_a", "", AgentUpdate, nil)); err != nil {
		t.Fatal(err)
	}
	select {
	case <-sub.Events():
		if d := time.Since(start); d > 2*time.Second {
			t.Errorf("事件过了 %v 才推送", d)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("单条事件没有按时间间隔写入")
	}
}

func TestPublishRejectsInvalid(t *testing.T) {
	bus, _ := newBus(t, Options{}, "ses_a")
	if err := bus.Publish(Event{Type: "x"}); err == nil {
		t.Error("缺少 session_id 应报错")
	}
	if err := bus.Publish(Event{SessionID: "ses_a", Type: "x", Data: json.RawMessage("{bad")}); err == nil {
		t.Error("非法 JSON 应报错")
	}
	// 外键失败的批次被丢弃，等待者拿到错误。
	_, err := bus.PublishSync(context.Background(), mustEvent(t, "ses_missing", "", AgentUpdate, nil))
	if err == nil {
		t.Error("不存在的会话应写库失败")
	}
}

func TestFilterMatch(t *testing.T) {
	ev := Event{SessionID: "s", TurnID: "t"}
	for f, want := range map[Filter]bool{{}: true, {SessionID: "s"}: true, {SessionID: "x"}: false, {SessionID: "s", TurnID: "t"}: true, {TurnID: "u"}: false} {
		if f.Match(ev) != want {
			t.Errorf("%+v.Match = %v", f, !want)
		}
	}
}

// TestStreamNoLossNoDuplicates 在并发写入的同时订阅，订阅者的缓冲区很小、处理又慢，
// 会被多次断开；Stream 必须补齐，送出的 seq 恰好是该会话的全部事件，严格递增、不重复。
func TestStreamNoLossNoDuplicates(t *testing.T) {
	bus, db := newBus(t, Options{SubscriberBuffer: 4, FlushInterval: 5 * time.Millisecond, MaxBatch: 16}, "ses_a", "ses_b")
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()

	const n = 600
	// 先写一部分历史事件。
	for i := range 100 {
		bus.Publish(mustEvent(t, "ses_a", "", AgentUpdate, map[string]int{"i": i}))
	}
	bus.Flush(ctx)

	var wg sync.WaitGroup
	wg.Go(func() {
		for i := 100; i < n; i++ {
			bus.Publish(mustEvent(t, "ses_a", "", AgentUpdate, map[string]int{"i": i}))
			bus.Publish(mustEvent(t, "ses_b", "", AgentUpdate, nil)) // 其他会话的干扰
			if i%50 == 0 {
				time.Sleep(time.Millisecond)
			}
		}
		bus.Publish(mustEvent(t, "ses_a", "trn_end", TurnFinished, nil))
	})

	var got []int64
	err := bus.Stream(ctx, Filter{SessionID: "ses_a"}, StreamOptions{
		Until:    func(ev Event) bool { return ev.Type == TurnFinished },
		PageSize: 37,
	}, func(ev Event) error {
		got = append(got, ev.Seq)
		if len(got)%20 == 0 {
			time.Sleep(2 * time.Millisecond) // 慢消费者，触发断开和补发
		}
		return nil
	})
	wg.Wait()
	if err != nil {
		t.Fatalf("Stream: %v", err)
	}
	want, _ := db.ListEvents(ctx, store.EventQuery{SessionID: "ses_a", Limit: 1000})
	if len(got) != len(want) || len(want) != n+1 {
		t.Fatalf("收到 %d 条，库里 %d 条，应为 %d", len(got), len(want), n+1)
	}
	for i := range want {
		if got[i] != want[i].Seq {
			t.Fatalf("第 %d 条 seq=%d，应为 %d", i, got[i], want[i].Seq)
		}
	}
}

func TestStreamResumesAfter(t *testing.T) {
	bus, _ := newBus(t, Options{}, "ses_a")
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	for i := range 10 {
		bus.Publish(mustEvent(t, "ses_a", fmt.Sprintf("trn_%d", i%2), AgentUpdate, nil))
	}
	bus.Flush(ctx)

	// 第一次读到第 4 条就断开。
	var first []int64
	errStop := errors.New("断开")
	err := bus.Stream(ctx, Filter{SessionID: "ses_a"}, StreamOptions{}, func(ev Event) error {
		if len(first) == 4 {
			return errStop
		}
		first = append(first, ev.Seq)
		return nil
	})
	if !errors.Is(err, errStop) {
		t.Fatalf("send 的错误应原样返回，得到 %v", err)
	}
	// 断线续传：从最后一个 seq 之后继续，再加一条实时事件。
	go func() {
		time.Sleep(50 * time.Millisecond)
		bus.Publish(mustEvent(t, "ses_a", "trn_1", TurnFinished, nil))
	}()
	var second []int64
	err = bus.Stream(ctx, Filter{SessionID: "ses_a"}, StreamOptions{After: first[len(first)-1], Until: func(ev Event) bool { return ev.Type == TurnFinished }},
		func(ev Event) error { second = append(second, ev.Seq); return nil })
	if err != nil {
		t.Fatal(err)
	}
	if fmt.Sprint(first) != "[1 2 3 4]" || fmt.Sprint(second) != "[5 6 7 8 9 10 11]" {
		t.Errorf("first=%v second=%v", first, second)
	}

	// 按轮次订阅。
	var turn1 []int64
	err = bus.Stream(ctx, Filter{SessionID: "ses_a", TurnID: "trn_1"}, StreamOptions{Until: func(ev Event) bool { return ev.Type == TurnFinished }},
		func(ev Event) error { turn1 = append(turn1, ev.Seq); return nil })
	if err != nil || fmt.Sprint(turn1) != "[2 4 6 8 10 11]" {
		t.Errorf("trn_1 的事件 = %v (%v)", turn1, err)
	}
}

func TestStreamHeartbeatAndCancel(t *testing.T) {
	bus, _ := newBus(t, Options{}, "ses_a")
	ctx, cancel := context.WithCancel(context.Background())
	var beats atomic.Int32
	done := make(chan error, 1)
	go func() {
		done <- bus.Stream(ctx, Filter{SessionID: "ses_a"}, StreamOptions{Heartbeat: 10 * time.Millisecond, OnHeartbeat: func() error {
			beats.Add(1)
			return nil
		}}, func(Event) error { return nil })
	}()
	time.Sleep(100 * time.Millisecond)
	cancel()
	select {
	case err := <-done:
		if !errors.Is(err, context.Canceled) {
			t.Errorf("取消后应返回 context.Canceled，得到 %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("取消后 Stream 没有返回")
	}
	if beats.Load() < 2 {
		t.Errorf("心跳只调用了 %d 次", beats.Load())
	}
}

func TestCloseEndsStreams(t *testing.T) {
	bus, _ := newBus(t, Options{}, "ses_a")
	done := make(chan error, 1)
	started := make(chan struct{})
	go func() {
		close(started)
		done <- bus.Stream(context.Background(), Filter{}, StreamOptions{}, func(Event) error { return nil })
	}()
	<-started
	time.Sleep(20 * time.Millisecond)
	if err := bus.Publish(mustEvent(t, "ses_a", "", AgentUpdate, nil)); err != nil {
		t.Fatal(err)
	}
	if err := bus.Close(context.Background()); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-done:
		if !errors.Is(err, ErrClosed) {
			t.Errorf("Bus 关闭后 Stream 应返回 ErrClosed，得到 %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("Bus 关闭后 Stream 没有返回")
	}
	if err := bus.Publish(mustEvent(t, "ses_a", "", AgentUpdate, nil)); !errors.Is(err, ErrClosed) {
		t.Errorf("关闭后发布应返回 ErrClosed，得到 %v", err)
	}
	if sub := bus.Subscribe(Filter{}); sub.Err() != ErrClosed {
		t.Errorf("关闭后订阅应立即结束")
	}
}

// DropSession 只断开订阅这个会话的订阅者：它们的 Stream 返回 ErrDropped，别的订阅照常收到事件。
func TestDropSessionEndsItsStreams(t *testing.T) {
	bus, _ := newBus(t, Options{}, "ses_a", "ses_b")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	live := make(chan struct{}, 1) // Stream 收到实时事件，说明已经订阅上
	dropped := make(chan error, 1)
	go func() {
		dropped <- bus.Stream(ctx, Filter{SessionID: "ses_a"}, StreamOptions{}, func(Event) error {
			select {
			case live <- struct{}{}:
			default:
			}
			return nil
		})
	}()
	other := bus.Subscribe(Filter{SessionID: "ses_b"})
	defer other.Close()
	all := bus.Subscribe(Filter{})
	defer all.Close()
	// Stream 先订阅、再补发：库里有事件时补发阶段就会送出，所以一直发到它收到为止。
	deadline := time.After(5 * time.Second)
	for received := false; !received; {
		if _, err := bus.PublishSync(ctx, mustEvent(t, "ses_a", "", AgentUpdate, nil)); err != nil {
			t.Fatal(err)
		}
		select {
		case <-live:
			received = true
		case <-time.After(20 * time.Millisecond):
		case <-deadline:
			t.Fatal("Stream 没有收到事件")
		}
	}

	bus.DropSession("ses_a")
	select {
	case err := <-dropped:
		if !errors.Is(err, ErrDropped) {
			t.Errorf("会话删除后 Stream 应返回 ErrDropped，得到 %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("会话删除后 Stream 没有返回")
	}
	for len(all.Events()) > 0 {
		<-all.Events()
	}
	if _, err := bus.PublishSync(ctx, mustEvent(t, "ses_b", "", AgentUpdate, nil)); err != nil {
		t.Fatal(err)
	}
	for _, sub := range []*Subscription{other, all} {
		select {
		case ev := <-sub.Events():
			if ev.SessionID != "ses_b" {
				t.Errorf("订阅 %+v 收到 %+v", sub.filter, ev)
			}
		case <-time.After(5 * time.Second):
			t.Fatalf("订阅 %+v 应继续收到事件", sub.filter)
		}
	}
	if other.Err() != nil || all.Err() != nil {
		t.Errorf("别的订阅不应被断开：%v, %v", other.Err(), all.Err())
	}
}
