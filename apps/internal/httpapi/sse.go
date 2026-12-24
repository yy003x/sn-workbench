package httpapi

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"mime"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/danielgtaylor/huma/v2"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
)

// sseWriteTimeout 是单次写 SSE 的超时：客户端不读时，最多卡住这么久就断开。
const sseWriteTimeout = 30 * time.Second

// SSEWriter 写 text/event-stream。不能并发使用。
type SSEWriter struct {
	w  http.ResponseWriter
	rc *http.ResponseController
}

// StartSSE 写出 SSE 的响应头（200、text/event-stream）并立即刷新。
func StartSSE(w http.ResponseWriter) *SSEWriter {
	h := w.Header()
	h.Set("Content-Type", "text/event-stream; charset=utf-8")
	h.Set("Cache-Control", "no-cache")
	h.Set("X-Accel-Buffering", "no")
	h.Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(http.StatusOK)
	sw := &SSEWriter{w: w, rc: http.NewResponseController(w)}
	sw.rc.Flush()
	return sw
}

// Send 写出一个 SSE 事件并刷新。id 为空时不写 id 行；data 中的换行拆成多个 data 行。
func (s *SSEWriter) Send(id, event string, data []byte) error {
	// 不支持写超时的 ResponseWriter（测试用的 httptest）返回 ErrNotSupported，忽略。
	if err := s.rc.SetWriteDeadline(time.Now().Add(sseWriteTimeout)); err != nil && !errors.Is(err, http.ErrNotSupported) {
		return err
	}
	var b bytes.Buffer
	if id != "" {
		b.WriteString("id: " + id + "\n")
	}
	if event != "" {
		b.WriteString("event: " + event + "\n")
	}
	for line := range bytes.SplitSeq(data, []byte("\n")) {
		b.WriteString("data: ")
		b.Write(bytes.TrimSuffix(line, []byte("\r")))
		b.WriteByte('\n')
	}
	b.WriteByte('\n')
	if _, err := s.w.Write(b.Bytes()); err != nil {
		return err
	}
	return s.rc.Flush()
}

// SendJSON 把 v 编码为 JSON 后写出。
func (s *SSEWriter) SendJSON(id, event string, v any) error {
	data, err := json.Marshal(v)
	if err != nil {
		return err
	}
	return s.Send(id, event, data)
}

// SendEvent 写出一条事件：id 为 seq，event 为事件类型，data 为 Event 的 JSON。
func (s *SSEWriter) SendEvent(ev events.Event) error {
	return s.SendJSON(strconv.FormatInt(ev.Seq, 10), ev.Type, apitypes.FromEvent(ev))
}

// Ping 写出心跳：event: ping，不带 id。
func (s *SSEWriter) Ping() error { return s.Send("", events.StreamPing, []byte("{}")) }

// EventStream 描述一次事件推送（会话事件的 SSE，以及新建会话、追问的 ?stream=1）。
type EventStream struct {
	Filter events.Filter
	// After 是续传位置，见 ResumeAfter。
	After int64
	// HistoryOnly 在历史事件全部补发后执行 Epilogue。
	HistoryOnly bool
	// Until 不为 nil 时，送出使它返回 true 的事件后结束推送（例如订阅的轮次结束）。
	Until func(events.Event) bool
	// Prelude 在推送事件之前调用，可以写出不带 id 的前置事件（例如 ?stream=1 开头的 session 事件）。
	Prelude func(*SSEWriter) error
	// Epilogue 在 Until 命中后调用，可以写出收尾事件（例如 end）。
	Epilogue func(*SSEWriter) error
}

// ServeEventStream 以 SSE 推送事件：先订阅，再从库里补发 After 之后的事件，最后转发实时事件，按 seq 去重；
// 等待期间按 PingInterval 发 ping。直到 Until 命中、客户端断开、服务退出或事件总线关闭才返回。
// 它负责写响应头，调用方之后不要再写响应。
func (s *Server) ServeEventStream(ctx context.Context, w http.ResponseWriter, es EventStream) error {
	if s.deps.Bus == nil {
		return errors.New("事件总线未配置")
	}
	sw := StartSSE(w)
	if es.Prelude != nil {
		if err := es.Prelude(sw); err != nil {
			return err
		}
	}
	err := s.deps.Bus.Stream(ctx, es.Filter, events.StreamOptions{
		After:       es.After,
		HistoryOnly: es.HistoryOnly,
		Until:       es.Until,
		Heartbeat:   s.deps.PingInterval,
		OnHeartbeat: sw.Ping,
	}, sw.SendEvent)
	if err == nil && es.Epilogue != nil {
		return es.Epilogue(sw)
	}
	return err
}

// ResumeAfter 解析续传位置：Last-Event-ID 请求头优先，其次 ?after= 参数；都没有时为 0。
// Huma 操作在输入里声明 `header:"Last-Event-ID"` 和 `query:"after"`（字符串）后传进来。
func ResumeAfter(lastEventID, after string) (int64, error) {
	v := strings.TrimSpace(lastEventID)
	if v == "" {
		v = strings.TrimSpace(after)
	}
	if v == "" {
		return 0, nil
	}
	n, err := strconv.ParseInt(v, 10, 64)
	if err != nil || n < 0 {
		return 0, apitypes.NewProblem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "Last-Event-ID 或 after 必须是非负整数")
	}
	return n, nil
}

// WantsEventStream 判断请求是否要 SSE（Accept 含 text/event-stream）。
func WantsEventStream(r *http.Request) bool {
	for part := range strings.SplitSeq(r.Header.Get("Accept"), ",") {
		if mt, _, err := mime.ParseMediaType(strings.TrimSpace(part)); err == nil && mt == "text/event-stream" {
			return true
		}
	}
	return false
}

// EventStreamContent 是 OpenAPI 里 text/event-stream 响应的声明，供返回 SSE 的操作在 Responses 里手动声明。
func EventStreamContent() *huma.MediaType {
	return &huma.MediaType{Schema: &huma.Schema{
		Type: huma.TypeString,
		Description: "SSE 流。每个事件依次是 `id: <seq>`、`event: <type>`、`data: <Event 的 JSON>`；" +
			"每 15 秒一个不带 id 的 `event: ping`。断线续传用 Last-Event-ID 请求头或 ?after= 参数。",
	}}
}
