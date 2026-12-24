// Package events 是事件的发布订阅：一个写入协程批量写库，提交成功后再推送给订阅者；
// Stream 实现「先订阅、再从库里补发、最后转发实时事件、按 seq 去重」的断线续传。
//
// 所有事件都必须经 Bus 写入，这样推送顺序和 seq 一致，订阅者才能放心地按 seq 去重。
package events

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"sn-workbench/apps/internal/store"
)

// Event 是一条事件，和 events 表的一行对应。
type Event = store.Event

// 写入 events 表的事件类型（执行计划 §8）。
const (
	SessionCreated      = "session.created"
	SessionStatus       = "session.status"
	TurnQueued          = "turn.queued"
	TurnStarted         = "turn.started"
	TurnFinished        = "turn.finished"
	PermissionRequested = "permission.requested"
	PermissionResolved  = "permission.resolved"
	AgentUpdate         = "agent.update"
	AgentStderr         = "agent.stderr"
	Error               = "error"
)

// 只出现在 SSE 流里、不写库的事件类型。
const (
	// StreamPing 每 15 秒发一次，不带 id。
	StreamPing = "ping"
	// StreamEnd 在订阅的轮次结束后发出，随后关闭连接。
	StreamEnd = "end"
	// StreamSession 是 ?stream=1 开头发出的会话快照。
	StreamSession = "session"
)

var (
	// ErrClosed 表示 Bus 已经关闭。
	ErrClosed = errors.New("事件总线已关闭")
	// ErrLagged 表示订阅者跟不上，缓冲区满了被断开；用 Stream 会自动从库里补上。
	ErrLagged = errors.New("订阅者落后太多，已断开")
	// ErrDropped 表示订阅的会话已经删除，订阅被断开。
	ErrDropped = errors.New("会话已删除")
)

// Options 是 Bus 的参数，零值字段取默认值。
type Options struct {
	// FlushInterval 是一批事件从第一条到写库的最长等待，默认 50 毫秒。
	FlushInterval time.Duration
	// MaxBatch 是一批最多的事件数，默认 200。
	MaxBatch int
	// SubscriberBuffer 是每个订阅者的缓冲区大小，默认 256。
	SubscriberBuffer int
	// Logger 默认丢弃日志。
	Logger *slog.Logger
}

// Bus 是事件总线。
type Bus struct {
	db       *store.DB
	interval time.Duration
	maxBatch int
	bufSize  int
	log      *slog.Logger

	in   chan item
	done chan struct{}

	mu     sync.RWMutex // 保护 closed 和向 in 发送
	closed bool

	subMu      sync.Mutex
	subs       map[*Subscription]struct{}
	subsClosed bool // closeSubscribers 之后不再接受新订阅
}

// item 是写入协程的一项输入：一条事件，或一次 flush 请求（ev 为 nil）。
type item struct {
	ev    *Event
	reply chan result // 不为 nil 时，提交后回传结果并立即写库
}

type result struct {
	ev  Event
	err error
}

// NewBus 创建事件总线并启动写入协程。
func NewBus(db *store.DB, opts Options) *Bus {
	if opts.FlushInterval <= 0 {
		opts.FlushInterval = 50 * time.Millisecond
	}
	if opts.MaxBatch <= 0 {
		opts.MaxBatch = 200
	}
	if opts.SubscriberBuffer <= 0 {
		opts.SubscriberBuffer = 256
	}
	if opts.Logger == nil {
		opts.Logger = slog.New(slog.DiscardHandler)
	}
	b := &Bus{
		db:       db,
		interval: opts.FlushInterval,
		maxBatch: opts.MaxBatch,
		bufSize:  opts.SubscriberBuffer,
		log:      opts.Logger,
		in:       make(chan item, 4*opts.MaxBatch),
		done:     make(chan struct{}),
		subs:     map[*Subscription]struct{}{},
	}
	go b.run()
	return b
}

// New 构造一条事件：data 编码为 JSON（nil 编码为 {}），时间取当前 UTC。
func New(sessionID, turnID, typ string, data any) (Event, error) {
	raw := json.RawMessage("{}")
	switch d := data.(type) {
	case nil:
	case json.RawMessage:
		if len(d) > 0 {
			raw = d
		}
	default:
		b, err := json.Marshal(data)
		if err != nil {
			return Event{}, fmt.Errorf("事件 %s 的数据无法编码：%w", typ, err)
		}
		raw = b
	}
	return Event{SessionID: sessionID, TurnID: turnID, Type: typ, Data: raw, CreatedAt: store.Now()}, nil
}

// Publish 把事件交给写入协程，立即返回；事件在最多 FlushInterval 之后写库并推送。
func (b *Bus) Publish(ev Event) error {
	if err := validate(&ev); err != nil {
		return err
	}
	return b.enqueue(item{ev: &ev})
}

// PublishSync 写入事件并等到它提交，返回带 seq 的事件。它会让当前这一批立即写库。
// 不要在 store.DB.Write 的回调里调用它（写连接被占用，会死锁）。
func (b *Bus) PublishSync(ctx context.Context, ev Event) (Event, error) {
	if err := validate(&ev); err != nil {
		return Event{}, err
	}
	reply := make(chan result, 1)
	if err := b.enqueue(item{ev: &ev, reply: reply}); err != nil {
		return Event{}, err
	}
	select {
	case r := <-reply:
		return r.ev, r.err
	case <-ctx.Done():
		return Event{}, ctx.Err()
	}
}

// Flush 等到在它之前交给 Bus 的事件都已写库并推送。
func (b *Bus) Flush(ctx context.Context) error {
	reply := make(chan result, 1)
	if err := b.enqueue(item{reply: reply}); err != nil {
		return err
	}
	select {
	case r := <-reply:
		return r.err
	case <-ctx.Done():
		return ctx.Err()
	}
}

// Close 写完已经交给 Bus 的事件，停止写入协程，并断开全部订阅。可以重复调用。
func (b *Bus) Close(ctx context.Context) error {
	b.mu.Lock()
	if !b.closed {
		b.closed = true
		close(b.in)
	}
	b.mu.Unlock()
	select {
	case <-b.done:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func validate(ev *Event) error {
	if ev.SessionID == "" || ev.Type == "" {
		return errors.New("事件缺少 session_id 或 type")
	}
	if len(ev.Data) == 0 {
		ev.Data = json.RawMessage("{}")
	} else if !json.Valid(ev.Data) {
		return fmt.Errorf("事件 %s 的数据不是合法 JSON", ev.Type)
	}
	if ev.CreatedAt.IsZero() {
		ev.CreatedAt = store.Now()
	}
	ev.Seq = 0
	return nil
}

func (b *Bus) enqueue(it item) error {
	b.mu.RLock()
	defer b.mu.RUnlock()
	if b.closed {
		return ErrClosed
	}
	b.in <- it
	return nil
}

// run 是写入协程：攒够 MaxBatch 条，或第一条到达后过了 FlushInterval，就写一次库。
func (b *Bus) run() {
	defer close(b.done)
	var (
		batch   []item
		timer   *time.Timer
		timerC  <-chan time.Time
		flushes []chan result
	)
	flush := func() {
		if timer != nil {
			timer.Stop()
			timer, timerC = nil, nil
		}
		b.commit(batch, flushes)
		batch, flushes = nil, nil
	}
	for {
		select {
		case it, ok := <-b.in:
			if !ok {
				flush()
				b.closeSubscribers(ErrClosed)
				return
			}
			if it.ev == nil {
				flushes = append(flushes, it.reply)
				flush()
				continue
			}
			batch = append(batch, it)
			if it.reply != nil || len(batch) >= b.maxBatch {
				flush()
				continue
			}
			if timer == nil {
				timer = time.NewTimer(b.interval)
				timerC = timer.C
			}
		case <-timerC:
			timer, timerC = nil, nil
			flush()
		}
	}
}

// commit 在一个事务里写入一批事件；成功后按 seq 顺序推送，再回复等待者。失败时重试两次，仍失败就丢弃这一批并记录错误。
func (b *Bus) commit(batch []item, flushes []chan result) {
	if len(batch) == 0 {
		for _, r := range flushes {
			r <- result{}
		}
		return
	}
	evs := make([]Event, len(batch))
	for i, it := range batch {
		evs[i] = *it.ev
	}
	var err error
	for attempt := range 3 {
		if attempt > 0 {
			time.Sleep(time.Duration(attempt) * 50 * time.Millisecond)
			for i := range evs {
				evs[i].Seq = 0
			}
		}
		err = b.db.Write(context.Background(), func(tx *store.Tx) error {
			return tx.AppendEvents(context.Background(), evs)
		})
		if err == nil {
			break
		}
	}
	if err != nil {
		b.log.Error("事件写库失败，丢弃这一批", "count", len(evs), "err", err)
	} else {
		b.broadcast(evs)
	}
	for i, it := range batch {
		if it.reply != nil {
			it.reply <- result{ev: evs[i], err: err}
		}
	}
	for _, r := range flushes {
		r <- result{err: err}
	}
}

// Filter 选择订阅的事件。空字段表示不限。
type Filter struct {
	SessionID string
	TurnID    string
}

// Match 判断事件是否符合筛选条件。
func (f Filter) Match(ev Event) bool {
	return (f.SessionID == "" || f.SessionID == ev.SessionID) && (f.TurnID == "" || f.TurnID == ev.TurnID)
}

// Subscription 是一个实时订阅。事件按 seq 递增送达；通道关闭后用 Err 查看原因。
type Subscription struct {
	bus    *Bus
	filter Filter
	ch     chan Event
	err    error
	once   sync.Once
}

// Subscribe 订阅之后提交的事件。订阅者跟不上时会被断开（Err 为 ErrLagged）。
// Bus 已关闭时返回一个已经结束的订阅（Err 为 ErrClosed）。
func (b *Bus) Subscribe(f Filter) *Subscription {
	s := &Subscription{bus: b, filter: f, ch: make(chan Event, b.bufSize)}
	b.subMu.Lock()
	defer b.subMu.Unlock()
	if b.subsClosed {
		s.err = ErrClosed
		s.once.Do(func() { close(s.ch) })
		return s
	}
	b.subs[s] = struct{}{}
	return s
}

// Events 返回事件通道。
func (s *Subscription) Events() <-chan Event { return s.ch }

// Err 在通道关闭后返回原因：ErrLagged、ErrDropped、ErrClosed，或主动 Close 时的 nil。
func (s *Subscription) Err() error {
	s.bus.subMu.Lock()
	defer s.bus.subMu.Unlock()
	return s.err
}

// Close 取消订阅。可以重复调用。
func (s *Subscription) Close() {
	s.bus.subMu.Lock()
	defer s.bus.subMu.Unlock()
	if _, ok := s.bus.subs[s]; ok {
		delete(s.bus.subs, s)
		s.once.Do(func() { close(s.ch) })
	}
}

func (b *Bus) broadcast(evs []Event) {
	b.subMu.Lock()
	defer b.subMu.Unlock()
	for s := range b.subs {
		for _, ev := range evs {
			if !s.filter.Match(ev) {
				continue
			}
			select {
			case s.ch <- ev:
			default:
				s.err = ErrLagged
				delete(b.subs, s)
				s.once.Do(func() { close(s.ch) })
			}
			if s.err != nil {
				break
			}
		}
	}
}

// DropSession 断开订阅某个会话的全部订阅者（会话删除之后调用），它们的 Err 为 ErrDropped。不限会话的订阅不受影响。
func (b *Bus) DropSession(sessionID string) {
	b.subMu.Lock()
	defer b.subMu.Unlock()
	for s := range b.subs {
		if s.filter.SessionID == sessionID {
			s.err = ErrDropped
			delete(b.subs, s)
			s.once.Do(func() { close(s.ch) })
		}
	}
}

func (b *Bus) closeSubscribers(err error) {
	b.subMu.Lock()
	defer b.subMu.Unlock()
	b.subsClosed = true
	for s := range b.subs {
		s.err = err
		delete(b.subs, s)
		s.once.Do(func() { close(s.ch) })
	}
}
