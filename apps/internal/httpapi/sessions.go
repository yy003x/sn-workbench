package httpapi

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"reflect"
	"strings"
	"time"

	"github.com/danielgtaylor/huma/v2"
	"github.com/danielgtaylor/huma/v2/adapters/humago"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
	"sn-workbench/apps/internal/session"
	"sn-workbench/apps/internal/store"
)

// AttachSessions 接上会话管理器。没有接上时，会话和执行器接口返回 503 unavailable（例如只导出 OpenAPI 文档时）。
// 要在开始处理请求之前调用。
func (s *Server) AttachSessions(m *session.Manager) { s.sessions.Store(m) }

func (s *Server) manager() (*session.Manager, error) {
	if m := s.sessions.Load(); m != nil {
		return m, nil
	}
	return nil, apitypes.NewProblem(http.StatusServiceUnavailable, apitypes.CodeUnavailable, "会话管理器没有启动")
}

// ---- 输入输出 ----

// 路径和查询参数逐个写在每个输入结构里：Huma 不读取未导出的嵌入结构。

type sessionPath struct {
	ID string `path:"id" doc:"会话 id"`
}

type createSessionInput struct {
	Wait   string `query:"wait" doc:"等待轮次结束或进入 awaiting_approval：1 或 true 表示最多等 max_wait，也可以写时长（例如 30s、2m，超过 max_wait 时按 max_wait）"`
	Stream string `query:"stream" doc:"为 1 或 true 时返回 text/event-stream：先发 session 事件，再推送这一轮的所有事件，最后发 end 事件"`
	Body   apitypes.CreateSessionRequest
}

type createTurnInput struct {
	ID     string `path:"id" doc:"会话 id"`
	Wait   string `query:"wait" doc:"等待轮次结束或进入 awaiting_approval：1 或 true 表示最多等 max_wait，也可以写时长（例如 30s、2m，超过 max_wait 时按 max_wait）"`
	Stream string `query:"stream" doc:"为 1 或 true 时返回 text/event-stream：先发 session 事件，再推送这一轮的所有事件，最后发 end 事件"`
	Body   apitypes.CreateTurnRequest
}

type listSessionsInput struct {
	Status    string `query:"status" enum:"starting,ready,busy,detached,failed,closed" doc:"按状态筛选"`
	Agent     string `query:"agent" doc:"按执行器筛选"`
	Workspace string `query:"workspace" doc:"按工作区筛选"`
	Limit     int    `query:"limit" minimum:"1" maximum:"500" default:"50"`
	Cursor    string `query:"cursor" doc:"上一页返回的 next_cursor"`
}

type listSessionsOutput struct{ Body apitypes.SessionList }

type sessionDetailOutput struct{ Body apitypes.SessionDetail }

type sessionOutput struct{ Body apitypes.Session }

type patchSessionInput struct {
	ID   string `path:"id" doc:"会话 id"`
	Body apitypes.PatchSessionRequest
}

type closeSessionInput struct {
	ID    string `path:"id" doc:"会话 id"`
	Purge bool   `query:"purge" doc:"为 true 时关闭后删除会话：轮次、事件、审批记录和执行器的 stderr 日志一并删除，不能恢复"`
}

type turnInput struct {
	ID     string `path:"id" doc:"会话 id"`
	TurnID string `path:"turnId" doc:"轮次 id"`
}

type turnOutput struct{ Body apitypes.Turn }

type eventsInput struct {
	ID          string `path:"id" doc:"会话 id"`
	After       string `query:"after" doc:"只返回 seq 大于它的事件（SSE 时也可以用 Last-Event-ID 请求头）"`
	Limit       int    `query:"limit" minimum:"1" maximum:"1000" default:"200" doc:"JSON 时一页的条数"`
	Turn        string `query:"turn" doc:"只要这一轮的事件；SSE 时该轮结束后发 end 事件并关闭"`
	LastEventID string `header:"Last-Event-ID" doc:"SSE 断线续传：上次收到的最后一个事件 id"`
}

type cancelInput struct {
	ID   string `path:"id" doc:"会话 id"`
	Body *apitypes.CancelRequest
}

type cancelOutput struct{ Body apitypes.CancelResult }

type decideInput struct {
	ID           string `path:"id" doc:"会话 id"`
	PermissionID string `path:"permissionId" doc:"审批 id"`
	Body         apitypes.DecisionRequest
}

type permissionOutput struct{ Body apitypes.Permission }

// ---- 注册 ----

func (s *Server) schemaRef(t reflect.Type, hint string) *huma.Schema {
	return s.api.OpenAPI().Components.Schemas.Schema(t, true, hint)
}

func (s *Server) jsonContent(t reflect.Type, hint string) map[string]*huma.MediaType {
	return map[string]*huma.MediaType{"application/json": {Schema: s.schemaRef(t, hint)}}
}

var locationHeader = map[string]*huma.Param{
	"Location": {Description: "会话的地址：/api/sessions/{id}", Schema: &huma.Schema{Type: huma.TypeString}},
}

// turnResponses 是新建会话和追问的响应声明（执行计划 §8「三种返回方式」）。
func (s *Server) turnResponses(withCreated bool) map[string]*huma.Response {
	turnResult := reflect.TypeFor[apitypes.TurnResult]()
	ok := s.jsonContent(turnResult, "TurnResult")
	ok["text/event-stream"] = &huma.MediaType{Schema: &huma.Schema{
		Type: huma.TypeString,
		Description: "?stream=1 时的 SSE 流：先是一个不带 id 的 `event: session`（data 为 StreamEnvelope），" +
			"然后是这一轮的事件（`id: <seq>`、`event: <type>`、`data: <Event>`），最后一个不带 id 的 `event: end`（data 为 StreamEnvelope）。",
	}}
	res := map[string]*huma.Response{
		"200": {Description: "?wait 时轮次已结束或在等待审批（JSON）；?stream=1 时为 SSE 流", Content: ok},
		"202": {Description: "轮次已排队（不带参数），或 ?wait 等待超时", Content: s.jsonContent(turnResult, "TurnResult"), Headers: locationHeader},
	}
	if withCreated {
		res["201"] = &huma.Response{
			Description: "没有 prompt：只创建了会话",
			Content:     s.jsonContent(reflect.TypeFor[apitypes.SessionCreated](), "SessionCreated"),
			Headers:     locationHeader,
		}
	}
	return res
}

func (s *Server) registerSessions() {
	// 只出现在 SSE 和事件 data 里的结构，也放进 components，方便客户端生成类型。
	s.schemaRef(reflect.TypeFor[apitypes.StreamEnvelope](), "StreamEnvelope")
	s.schemaRef(reflect.TypeFor[apitypes.StderrLine](), "StderrLine")
	s.schemaRef(reflect.TypeFor[apitypes.ErrorInfo](), "ErrorInfo")

	register(s, huma.Operation{
		OperationID: "createSession",
		Method:      http.MethodPost,
		Path:        "/api/sessions",
		Summary:     "新建会话",
		Description: "创建会话并在后台启动执行器；带 prompt 时同时排入第一轮。返回方式见 wait 和 stream 参数：" +
			"不带参数时返回 202（没有 prompt 时 201）；wait 和 stream 不能同时使用。",
		Tags:      []string{"sessions"},
		Responses: s.turnResponses(true),
		Errors:    []int{http.StatusBadRequest, http.StatusUnauthorized, http.StatusUnprocessableEntity, http.StatusServiceUnavailable},
	}, s.createSession)

	register(s, huma.Operation{
		OperationID: "listSessions",
		Method:      http.MethodGet,
		Path:        "/api/sessions",
		Summary:     "会话列表",
		Description: "按 updated_at 倒序分页。",
		Tags:        []string{"sessions"},
		Errors:      []int{http.StatusBadRequest, http.StatusUnauthorized},
	}, s.listSessions)

	register(s, huma.Operation{
		OperationID: "getSession",
		Method:      http.MethodGet,
		Path:        "/api/sessions/{id}",
		Summary:     "会话详情",
		Description: "会话、最近 20 轮（按序号升序）和等待审批的请求。",
		Tags:        []string{"sessions"},
		Errors:      []int{http.StatusUnauthorized, http.StatusNotFound},
	}, s.getSession)

	register(s, huma.Operation{
		OperationID: "patchSession",
		Method:      http.MethodPatch,
		Path:        "/api/sessions/{id}",
		Summary:     "修改会话",
		Description: "修改 model、effort、权限档和标题。有轮次在运行或进程正在启动时返回 409 session_busy；" +
			"会话有进程时立即应用到执行器（执行器拒绝时返回 400 invalid_option_value，设置不变）；" +
			"会话为 detached 或 failed 时先保存，下次续接时生效。",
		Tags:   []string{"sessions"},
		Errors: []int{http.StatusBadRequest, http.StatusUnauthorized, http.StatusNotFound, http.StatusConflict, http.StatusUnprocessableEntity},
	}, s.patchSession)

	register(s, huma.Operation{
		OperationID: "closeSession",
		Method:      http.MethodDelete,
		Path:        "/api/sessions/{id}",
		Summary:     "关闭或删除会话",
		Description: "取消排队和运行中的轮次，结束执行器进程，会话变为 closed（历史保留）。已关闭时原样返回。" +
			"带 purge=true 时关闭后删除会话：轮次、事件、审批记录和执行器的 stderr 日志一并删除，返回删除前的会话；" +
			"之后访问这个会话返回 404，订阅它的事件流随之结束。",
		Tags:   []string{"sessions"},
		Errors: []int{http.StatusUnauthorized, http.StatusNotFound, http.StatusServiceUnavailable},
	}, s.closeSession)

	register(s, huma.Operation{
		OperationID: "createTurn",
		Method:      http.MethodPost,
		Path:        "/api/sessions/{id}/turns",
		Summary:     "追问",
		Description: "在会话里排入一轮；同一会话的轮次严格串行。会话为 detached 或 failed 时，轮次开始前先续接" +
			"（执行器既不支持 resume 也不支持 load 时返回 409 resume_unsupported）。返回方式同新建会话。",
		Tags:      []string{"sessions"},
		Responses: s.turnResponses(false),
		Errors: []int{http.StatusBadRequest, http.StatusUnauthorized, http.StatusNotFound, http.StatusConflict,
			http.StatusUnprocessableEntity, http.StatusTooManyRequests, http.StatusServiceUnavailable},
	}, s.createTurn)

	register(s, huma.Operation{
		OperationID: "getTurn",
		Method:      http.MethodGet,
		Path:        "/api/sessions/{id}/turns/{turnId}",
		Summary:     "轮次详情",
		Tags:        []string{"sessions"},
		Errors:      []int{http.StatusUnauthorized, http.StatusNotFound},
	}, s.getTurn)

	register(s, huma.Operation{
		OperationID: "listEvents",
		Method:      http.MethodGet,
		Path:        "/api/sessions/{id}/events",
		Summary:     "会话事件",
		Description: "默认返回 JSON 分页；请求头 Accept 含 text/event-stream 时改为 SSE：先补发 after（或 Last-Event-ID）之后的事件，" +
			"再推送实时事件，不丢不重。带 turn 参数时 SSE 在该轮结束后发 end 事件（data 为 StreamEnvelope）并关闭。",
		Tags: []string{"sessions"},
		Responses: map[string]*huma.Response{
			"200": {
				Description: "JSON 分页，或 SSE 流",
				Content: map[string]*huma.MediaType{
					"application/json":  {Schema: s.schemaRef(reflect.TypeFor[apitypes.EventPage](), "EventPage")},
					"text/event-stream": EventStreamContent(),
				},
			},
		},
		Errors: []int{http.StatusBadRequest, http.StatusUnauthorized, http.StatusNotFound},
	}, s.listEvents)

	register(s, huma.Operation{
		OperationID: "cancelTurns",
		Method:      http.MethodPost,
		Path:        "/api/sessions/{id}/cancel",
		Summary:     "取消轮次",
		Description: "不指定 turn_id 时取消运行中和排队中的全部轮次。排队中的轮次直接变为 canceled；运行中的轮次发 session/cancel，" +
			"5 秒后还没结束向执行器进程组发 SIGTERM，再过 5 秒发 SIGKILL。等运行中的轮次结束后返回。",
		Tags:   []string{"sessions"},
		Errors: []int{http.StatusUnauthorized, http.StatusNotFound, http.StatusUnprocessableEntity},
	}, s.cancelTurns)

	register(s, huma.Operation{
		OperationID: "decidePermission",
		Method:      http.MethodPost,
		Path:        "/api/sessions/{id}/permissions/{permissionId}",
		Summary:     "回复审批",
		Description: "选择执行器给出的任一选项（包括 always 类选项）。审批已不是 pending 时返回 409 permission_not_pending；" +
			"optionId 不是这个审批的选项时返回 400 invalid_request。",
		Tags:   []string{"sessions"},
		Errors: []int{http.StatusBadRequest, http.StatusUnauthorized, http.StatusNotFound, http.StatusConflict, http.StatusUnprocessableEntity},
	}, s.decidePermission)
}

// ---- 返回方式 ----

// returnMode 是新建会话和追问的返回方式。
type returnMode struct {
	wait   time.Duration // 0 表示不等
	stream bool
}

func (s *Server) parseReturnMode(wait, stream string) (returnMode, error) {
	var rm returnMode
	maxWait := 30 * time.Minute
	if s.deps.Config != nil {
		maxWait = s.deps.Config.Limits.MaxWait.D()
	}
	switch v := strings.ToLower(strings.TrimSpace(wait)); v {
	case "", "0", "false":
	case "1", "true":
		rm.wait = maxWait
	default:
		d, err := time.ParseDuration(v)
		if err != nil || d <= 0 {
			return rm, apitypes.NewProblem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "wait 必须是 1、true 或时长（例如 30s、2m）")
		}
		rm.wait = min(d, maxWait)
	}
	switch v := strings.ToLower(strings.TrimSpace(stream)); v {
	case "", "0", "false":
	case "1", "true":
		rm.stream = true
	default:
		return rm, apitypes.NewProblem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "stream 必须是 1 或 true")
	}
	if rm.wait > 0 && rm.stream {
		return rm, apitypes.NewProblem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "wait 和 stream 不能同时使用")
	}
	return rm, nil
}

// writeJSON 写出 JSON 响应。
func writeJSON(hctx huma.Context, status int, location string, body any) {
	data, err := json.Marshal(body)
	if err != nil {
		status, data = http.StatusInternalServerError, []byte(`{"title":"Internal Server Error","status":500,"code":"internal"}`)
	}
	hctx.SetHeader("Content-Type", "application/json")
	if location != "" {
		hctx.SetHeader("Location", location)
	}
	hctx.SetStatus(status)
	hctx.BodyWriter().Write(data)
}

// respondTurn 按返回方式响应新建会话或追问。
func (s *Server) respondTurn(ctx context.Context, m *session.Manager, sessionID, turnID string, rm returnMode) (*huma.StreamResponse, error) {
	location := "/api/sessions/" + sessionID
	if rm.stream {
		return &huma.StreamResponse{Body: func(hctx huma.Context) {
			r, w := humago.Unwrap(hctx)
			s.streamTurn(r.Context(), w, m, sessionID, turnID)
		}}, nil
	}
	status := http.StatusAccepted
	if rm.wait > 0 {
		done, err := m.WaitTurn(ctx, sessionID, turnID, rm.wait)
		if err != nil {
			return nil, err
		}
		if done {
			status = http.StatusOK
		}
	}
	res, err := m.Result(ctx, sessionID, turnID)
	if err != nil {
		return nil, err
	}
	return &huma.StreamResponse{Body: func(hctx huma.Context) { writeJSON(hctx, status, location, res) }}, nil
}

// streamTurn 以 SSE 推送一轮：session 事件、这一轮的全部事件、end 事件。
func (s *Server) streamTurn(ctx context.Context, w http.ResponseWriter, m *session.Manager, sessionID, turnID string) {
	envelope := func(sw *SSEWriter, event string) error {
		res, err := m.Result(context.WithoutCancel(ctx), sessionID, turnID)
		if err != nil {
			return err
		}
		return sw.SendJSON("", event, apitypes.StreamEnvelope{Session: res.Session, Turn: res.Turn})
	}
	err := s.ServeEventStream(ctx, w, EventStream{
		Filter:   events.Filter{SessionID: sessionID, TurnID: turnID},
		Until:    func(ev events.Event) bool { return ev.Type == events.TurnFinished && ev.TurnID == turnID },
		Prelude:  func(sw *SSEWriter) error { return envelope(sw, events.StreamSession) },
		Epilogue: func(sw *SSEWriter) error { return envelope(sw, events.StreamEnd) },
	})
	if err != nil && ctx.Err() == nil && !errors.Is(err, events.ErrClosed) && !errors.Is(err, events.ErrDropped) {
		s.log.Warn("推送轮次事件中断", "session", sessionID, "turn", turnID, "err", err)
	}
}

// ---- 处理 ----

func (s *Server) createSession(ctx context.Context, in *createSessionInput) (*huma.StreamResponse, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	rm, err := s.parseReturnMode(in.Wait, in.Stream)
	if err != nil {
		return nil, err
	}
	if rm.stream && in.Body.Prompt == nil {
		return nil, apitypes.NewProblem(http.StatusBadRequest, apitypes.CodeInvalidRequest, "stream=1 需要 prompt")
	}
	created, err := m.Create(ctx, in.Body)
	if err != nil {
		return nil, err
	}
	if created.TurnID != "" {
		return s.respondTurn(ctx, m, created.SessionID, created.TurnID, rm)
	}
	if rm.wait > 0 {
		if _, err := m.WaitSettled(ctx, created.SessionID, rm.wait); err != nil {
			return nil, err
		}
	}
	sess, err := m.Session(ctx, created.SessionID)
	if err != nil {
		return nil, err
	}
	location := "/api/sessions/" + created.SessionID
	return &huma.StreamResponse{Body: func(hctx huma.Context) {
		writeJSON(hctx, http.StatusCreated, location, apitypes.SessionCreated{Session: sess})
	}}, nil
}

func (s *Server) createTurn(ctx context.Context, in *createTurnInput) (*huma.StreamResponse, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	rm, err := s.parseReturnMode(in.Wait, in.Stream)
	if err != nil {
		return nil, err
	}
	turnID, err := m.AddTurn(ctx, in.ID, in.Body.Prompt)
	if err != nil {
		return nil, err
	}
	return s.respondTurn(ctx, m, in.ID, turnID, rm)
}

func (s *Server) listSessions(ctx context.Context, in *listSessionsInput) (*listSessionsOutput, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	list, err := m.List(ctx, session.ListQuery{Status: in.Status, Agent: in.Agent, Workspace: in.Workspace, Limit: in.Limit, Cursor: in.Cursor})
	if err != nil {
		return nil, err
	}
	return &listSessionsOutput{Body: list}, nil
}

func (s *Server) getSession(ctx context.Context, in *sessionPath) (*sessionDetailOutput, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	d, err := m.Detail(ctx, in.ID)
	if err != nil {
		return nil, err
	}
	return &sessionDetailOutput{Body: d}, nil
}

func (s *Server) patchSession(ctx context.Context, in *patchSessionInput) (*sessionOutput, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	sess, err := m.Patch(ctx, in.ID, in.Body)
	if err != nil {
		return nil, err
	}
	return &sessionOutput{Body: sess}, nil
}

func (s *Server) closeSession(ctx context.Context, in *closeSessionInput) (*sessionOutput, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	closeOrDelete := m.Close
	if in.Purge {
		closeOrDelete = m.Delete
	}
	sess, err := closeOrDelete(ctx, in.ID)
	if err != nil {
		return nil, err
	}
	return &sessionOutput{Body: sess}, nil
}

func (s *Server) getTurn(ctx context.Context, in *turnInput) (*turnOutput, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	t, err := m.Turn(ctx, in.ID, in.TurnID)
	if err != nil {
		return nil, err
	}
	return &turnOutput{Body: t}, nil
}

func (s *Server) cancelTurns(ctx context.Context, in *cancelInput) (*cancelOutput, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	turnID := ""
	if in.Body != nil && in.Body.TurnID != nil {
		turnID = *in.Body.TurnID
	}
	ids, err := m.Cancel(ctx, in.ID, turnID)
	if err != nil {
		return nil, err
	}
	return &cancelOutput{Body: apitypes.CancelResult{CanceledTurns: ids}}, nil
}

func (s *Server) decidePermission(ctx context.Context, in *decideInput) (*permissionOutput, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	p, err := m.Decide(ctx, in.ID, in.PermissionID, in.Body.OptionID)
	if err != nil {
		return nil, err
	}
	return &permissionOutput{Body: p}, nil
}

func (s *Server) listEvents(ctx context.Context, in *eventsInput) (*huma.StreamResponse, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	after, err := ResumeAfter("", in.After)
	if err != nil {
		return nil, err
	}
	// SSE 续传时 Last-Event-ID 优先；它无效时只在真的要 SSE 时报错。
	sseAfter, sseErr := ResumeAfter(in.LastEventID, in.After)
	if _, err := m.Session(ctx, in.ID); err != nil {
		return nil, err
	}
	var turn *apitypes.Turn
	if in.Turn != "" {
		t, err := m.Turn(ctx, in.ID, in.Turn)
		if err != nil {
			return nil, err
		}
		turn = &t
	}
	return &huma.StreamResponse{Body: func(hctx huma.Context) {
		r, w := humago.Unwrap(hctx)
		if !WantsEventStream(r) {
			s.writeEventPage(hctx, in.ID, in.Turn, after, in.Limit)
			return
		}
		if p, ok := sseErr.(*apitypes.Problem); ok {
			writeProblem(w, p)
			return
		}
		s.streamEvents(r.Context(), w, m, in.ID, turn, sseAfter)
	}}, nil
}

func (s *Server) writeEventPage(hctx huma.Context, sessionID, turnID string, after int64, limit int) {
	ctx := hctx.Context()
	evs, err := s.deps.Store.ListEvents(ctx, store.EventQuery{SessionID: sessionID, TurnID: turnID, After: after, Limit: limit})
	if err != nil {
		s.log.Error("读取事件失败", "session", sessionID, "err", err)
		_, w := humago.Unwrap(hctx)
		writeProblem(w, apitypes.NewProblem(http.StatusInternalServerError, apitypes.CodeInternal, "服务内部错误"))
		return
	}
	page := apitypes.EventPage{Events: make([]apitypes.Event, 0, len(evs)), NextAfter: after}
	for _, ev := range evs {
		page.Events = append(page.Events, apitypes.FromEvent(ev))
		page.NextAfter = ev.Seq
	}
	writeJSON(hctx, http.StatusOK, "", page)
}

// streamEvents 以 SSE 推送会话事件；指定了轮次时，该轮结束后发 end 事件并结束。
func (s *Server) streamEvents(ctx context.Context, w http.ResponseWriter, m *session.Manager, sessionID string, turn *apitypes.Turn, after int64) {
	es := EventStream{Filter: events.Filter{SessionID: sessionID}, After: after}
	if turn != nil {
		turnID := turn.ID
		es.Filter.TurnID = turnID
		end := func(sw *SSEWriter) error {
			res, err := m.Result(context.WithoutCancel(ctx), sessionID, turnID)
			if err != nil {
				return err
			}
			return sw.SendJSON("", events.StreamEnd, apitypes.StreamEnvelope{Session: res.Session, Turn: res.Turn})
		}
		es.Until = func(ev events.Event) bool { return ev.Type == events.TurnFinished && ev.TurnID == turnID }
		es.Epilogue = end
		// 轮次已经结束、续传位置之后也没有它的事件了：直接发 end。
		if s.turnDrained(ctx, sessionID, turnID, after) {
			sw := StartSSE(w)
			end(sw)
			return
		}
	}
	err := s.ServeEventStream(ctx, w, es)
	if err != nil && ctx.Err() == nil && !errors.Is(err, events.ErrClosed) && !errors.Is(err, events.ErrDropped) {
		s.log.Warn("推送会话事件中断", "session", sessionID, "err", err)
	}
}

// turnDrained 报告轮次是否已结束，并且 after 之后没有它的事件。
func (s *Server) turnDrained(ctx context.Context, sessionID, turnID string, after int64) bool {
	t, err := s.deps.Store.GetTurn(ctx, turnID)
	if err != nil {
		return false
	}
	switch t.Status {
	case apitypes.TurnQueued, apitypes.TurnRunning, apitypes.TurnAwaitingApproval:
		return false
	}
	// 结束事件可能还在事件总线里没写库。
	fctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	s.deps.Bus.Flush(fctx)
	cancel()
	evs, err := s.deps.Store.ListEvents(ctx, store.EventQuery{SessionID: sessionID, TurnID: turnID, After: after, Limit: 1})
	return err == nil && len(evs) == 0
}
