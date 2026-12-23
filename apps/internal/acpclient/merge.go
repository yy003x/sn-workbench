package acpclient

import (
	"encoding/json"
	"strings"
	"sync"
	"time"
)

// DefaultMergeWindow 是片段合并的时间窗口（执行计划 D9）：一条合并事件从第一个片段起最多攒 50 毫秒。
const DefaultMergeWindow = 50 * time.Millisecond

// merger 把同一会话里连续到达的消息片段（或思考片段）合并成一条 update：
//
//   - 只合并 content 为纯文本、没有其他字段（_meta、annotations 等）的 agent_message_chunk 和 agent_thought_chunk；
//   - 类型或 messageId 变化、收到其他 update、窗口到期、或调用 flush 时，把攒下的片段作为一条 update 送出；
//   - 只攒了一个片段时原样送出，多个片段时送出 {"sessionUpdate","content":{"type":"text","text"},"messageId"?}。
//
// emit 在持有锁的情况下调用，保证送出的顺序与到达的顺序一致；emit 里不能再调用 merger。
type merger struct {
	window time.Duration
	emit   func(sessionID string, u Update)

	mu      sync.Mutex
	pending map[string]*pendingChunks
	gen     uint64
}

type pendingChunks struct {
	gen       uint64
	kind      string
	messageID string // messageId 的原始 JSON；没有时为空
	first     json.RawMessage
	texts     []string
	timer     *time.Timer
}

func newMerger(window time.Duration, emit func(string, Update)) *merger {
	if window <= 0 {
		window = DefaultMergeWindow
	}
	return &merger{window: window, emit: emit, pending: map[string]*pendingChunks{}}
}

// add 处理一条 update。chunk 为 nil 表示不能合并。
func (m *merger) add(sessionID string, u Update, chunk *mergeableChunk) {
	m.mu.Lock()
	defer m.mu.Unlock()
	p := m.pending[sessionID]
	if chunk == nil {
		if p != nil {
			m.flushLocked(sessionID, p)
		}
		m.emit(sessionID, u)
		return
	}
	if p != nil && (p.kind != u.Kind || p.messageID != chunk.messageID) {
		m.flushLocked(sessionID, p)
		p = nil
	}
	if p == nil {
		m.gen++
		gen := m.gen
		p = &pendingChunks{gen: gen, kind: u.Kind, messageID: chunk.messageID, first: u.Raw}
		p.timer = time.AfterFunc(m.window, func() { m.flushGen(sessionID, gen) })
		m.pending[sessionID] = p
	}
	p.texts = append(p.texts, u.Text)
}

// flush 立即送出会话里攒下的片段。
func (m *merger) flush(sessionID string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if p := m.pending[sessionID]; p != nil {
		m.flushLocked(sessionID, p)
	}
}

// drop 丢弃会话里攒下的片段（load 回放时用不到，正常不会有）。
func (m *merger) drop(sessionID string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if p := m.pending[sessionID]; p != nil {
		p.timer.Stop()
		delete(m.pending, sessionID)
	}
}

// flushGen 是定时器的回调：只送出它所属的那一批。
func (m *merger) flushGen(sessionID string, gen uint64) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if p := m.pending[sessionID]; p != nil && p.gen == gen {
		m.flushLocked(sessionID, p)
	}
}

func (m *merger) flushLocked(sessionID string, p *pendingChunks) {
	p.timer.Stop()
	delete(m.pending, sessionID)
	text := strings.Join(p.texts, "")
	raw := p.first
	if len(p.texts) > 1 {
		merged := struct {
			SessionUpdate string          `json:"sessionUpdate"`
			Content       textContent     `json:"content"`
			MessageID     json.RawMessage `json:"messageId,omitempty"`
		}{SessionUpdate: p.kind, Content: textContent{Type: "text", Text: text}}
		if p.messageID != "" {
			merged.MessageID = json.RawMessage(p.messageID)
		}
		if b, err := json.Marshal(merged); err == nil {
			raw = b
		}
	}
	m.emit(sessionID, Update{Kind: p.kind, Raw: raw, Text: text})
}

type textContent struct {
	Type string `json:"type"`
	Text string `json:"text"`
}

// mergeableChunk 是可以合并的片段的信息。
type mergeableChunk struct {
	messageID string
}

// parseUpdate 解析 params.update，返回 Update；可以合并的片段另外返回 mergeableChunk。
func parseUpdate(raw json.RawMessage) (Update, *mergeableChunk, error) {
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(raw, &fields); err != nil {
		return Update{}, nil, err
	}
	var kind string
	if err := json.Unmarshal(fields["sessionUpdate"], &kind); err != nil {
		return Update{}, nil, err
	}
	u := Update{Kind: kind, Raw: raw}
	if kind != UpdateAgentMessageChunk && kind != UpdateAgentThoughtChunk {
		return u, nil, nil
	}
	var content map[string]json.RawMessage
	if err := json.Unmarshal(fields["content"], &content); err != nil {
		return u, nil, nil
	}
	var ctype, text string
	if json.Unmarshal(content["type"], &ctype) != nil || ctype != "text" || json.Unmarshal(content["text"], &text) != nil {
		return u, nil, nil
	}
	u.Text = text
	for k := range content {
		if k != "type" && k != "text" {
			return u, nil, nil
		}
	}
	chunk := &mergeableChunk{}
	for k, v := range fields {
		switch k {
		case "sessionUpdate", "content":
		case "messageId":
			if string(v) != "null" {
				chunk.messageID = string(v)
			}
		default:
			return u, nil, nil
		}
	}
	return u, chunk, nil
}
