package events

import (
	"context"
	"errors"
	"time"

	"sn-workbench/apps/internal/store"
)

// StreamOptions 控制 Stream 的行为。
type StreamOptions struct {
	// After 只送 seq 大于它的事件（断线续传时为 Last-Event-ID）。
	After int64
	// HistoryOnly 补发完持久化事件就返回，用于已经结束的轮次。
	HistoryOnly bool
	// Until 不为 nil 时，送出一个使它返回 true 的事件后 Stream 返回 nil（例如订阅的轮次结束）。
	Until func(Event) bool
	// Heartbeat 大于 0 时，等待实时事件期间每隔这么久调用一次 OnHeartbeat（SSE 的 ping）。
	Heartbeat   time.Duration
	OnHeartbeat func() error
	// PageSize 是从库里补发时每次读取的条数，默认 500。
	PageSize int
}

// Stream 把符合 f 的事件按 seq 升序交给 send：先订阅，再从库里补发 After 之后的历史事件，
// 最后转发实时事件，并按 seq 去重，保证不丢不重。订阅者落后被断开时，自动重新订阅并从库里补上。
//
// 返回 nil 表示 Until 命中或历史补发完成；ctx 结束时返回 ctx.Err()；send 或 OnHeartbeat 出错时返回该错误；
// 会话被删除时返回 ErrDropped；Bus 关闭时返回 ErrClosed。send 和 OnHeartbeat 都在调用者的协程里执行，不会并发。
func (b *Bus) Stream(ctx context.Context, f Filter, opts StreamOptions, send func(Event) error) error {
	pageSize := opts.PageSize
	if pageSize <= 0 {
		pageSize = 500
	}
	pageSize = min(pageSize, store.MaxEventPage)
	last := opts.After
	deliver := func(ev Event) (stop bool, err error) {
		if ev.Seq <= last {
			return false, nil // 补发和实时事件重叠的部分
		}
		if err := send(ev); err != nil {
			return false, err
		}
		last = ev.Seq
		return opts.Until != nil && opts.Until(ev), nil
	}

	if opts.HistoryOnly {
		_, err := b.backfill(ctx, f, &last, pageSize, deliver)
		return err
	}

	var heartbeat <-chan time.Time
	if opts.Heartbeat > 0 && opts.OnHeartbeat != nil {
		t := time.NewTicker(opts.Heartbeat)
		defer t.Stop()
		heartbeat = t.C
	}

	for {
		sub := b.Subscribe(f)
		stop, err := b.backfill(ctx, f, &last, pageSize, deliver)
		if err != nil || stop {
			sub.Close()
			return err
		}
		lagged := false
		for !lagged {
			select {
			case ev, ok := <-sub.Events():
				if !ok {
					switch err := sub.Err(); {
					case errors.Is(err, ErrLagged):
						lagged = true // 重新订阅，从 last 之后补发
						continue
					case errors.Is(err, ErrDropped):
						return ErrDropped
					}
					return ErrClosed
				}
				stop, err := deliver(ev)
				if err != nil || stop {
					sub.Close()
					return err
				}
			case <-heartbeat:
				if err := opts.OnHeartbeat(); err != nil {
					sub.Close()
					return err
				}
			case <-ctx.Done():
				sub.Close()
				return ctx.Err()
			}
		}
	}
}

// backfill 从库里按页读取 *last 之后的事件并送出。
func (b *Bus) backfill(ctx context.Context, f Filter, last *int64, pageSize int, deliver func(Event) (bool, error)) (bool, error) {
	for {
		if err := ctx.Err(); err != nil {
			return false, err
		}
		evs, err := b.db.ListEvents(ctx, store.EventQuery{SessionID: f.SessionID, TurnID: f.TurnID, After: *last, Limit: pageSize})
		if err != nil {
			return false, err
		}
		for _, ev := range evs {
			stop, err := deliver(ev)
			if err != nil || stop {
				return stop, err
			}
		}
		if len(evs) < pageSize {
			return false, nil
		}
	}
}
