//go:build e2e

package e2e

import (
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"

	"sn-workbench/apps/internal/apitypes"
)

// curl 流程：分别走 Unix socket 和 TCP（Bearer token），测试 wait、stream、异步、追问、取消、审批。
func TestCurlFlows(t *testing.T) {
	t.Parallel()
	s := newServer(t, serverOptions{tcp: true})
	s.start()
	for _, via := range []transport{viaUnix, viaTCP} {
		t.Run(string(via), func(t *testing.T) {
			ws := filepath.Join(s.ws, string(via))
			if err := os.MkdirAll(ws, 0o755); err != nil {
				t.Fatal(err)
			}
			body := func(mode, prompt string) map[string]any {
				b := s.sessionBody("mock", mode, prompt)
				b["workspace"] = ws
				return b
			}

			// wait：轮次结束后返回 200。
			var res apitypes.TurnResult
			r := s.call(request{via: via, method: "POST", path: "/api/sessions?wait=1", body: body("", "hello wait")}, http.StatusOK, &res)
			sid := res.Session.ID
			if res.Turn.Status != apitypes.TurnSucceeded || deref(res.Turn.ResultText) != "hello wait" || res.Session.Status != apitypes.SessionReady {
				t.Fatalf("wait：%+v", res)
			}
			if loc := r.header.Get("Location"); loc != "/api/sessions/"+sid {
				t.Errorf("Location = %q", loc)
			}

			// 追问：复用同一个 ACP 会话。
			var next apitypes.TurnResult
			s.call(request{via: via, method: "POST", path: "/api/sessions/" + sid + "/turns?wait=30s", body: map[string]any{"prompt": "follow up"}}, http.StatusOK, &next)
			if next.Turn.Status != apitypes.TurnSucceeded || deref(next.Turn.ResultText) != "follow up" || next.Turn.Index != 2 ||
				deref(next.Session.ACPSessionID) != deref(res.Session.ACPSessionID) {
				t.Errorf("追问：%+v / %+v", next.Turn, next.Session)
			}

			// stream：先 session，再这一轮的事件（带 id），最后 end。
			sr := s.curl(request{via: via, method: "POST", path: "/api/sessions?stream=1", body: body("", "hello stream"), stream: true})
			if sr.status != http.StatusOK || !strings.HasPrefix(sr.header.Get("Content-Type"), "text/event-stream") {
				t.Fatalf("stream：%s %s", sr, sr.header)
			}
			evs := parseSSE(string(sr.body))
			if len(evs) < 4 || evs[0].event != "session" || evs[len(evs)-1].event != "end" {
				t.Fatalf("stream 的事件 = %+v", evs)
			}
			var end apitypes.StreamEnvelope
			json.Unmarshal([]byte(evs[len(evs)-1].data), &end)
			if end.Turn.Status != apitypes.TurnSucceeded || deref(end.Turn.ResultText) != "hello stream" {
				t.Errorf("end = %+v", end.Turn)
			}
			last := int64(0)
			var types []string
			for _, ev := range evs[1 : len(evs)-1] {
				if ev.event == "ping" {
					continue
				}
				seq, err := strconv.ParseInt(ev.id, 10, 64)
				if err != nil || seq <= last {
					t.Errorf("事件的 id 应递增：%+v", ev)
				}
				last = seq
				var e apitypes.Event
				if err := json.Unmarshal([]byte(ev.data), &e); err != nil || e.Type != ev.event || e.Seq != seq || deref(e.TurnID) != end.Turn.ID {
					t.Errorf("事件 = %+v（%v）", ev, err)
				}
				types = append(types, ev.event)
			}
			if !strings.Contains(strings.Join(types, ","), "turn.started") || types[len(types)-1] != "turn.finished" {
				t.Errorf("事件类型 = %v", types)
			}

			// 断线续传：带 Last-Event-ID 重新订阅这一轮，只补发它之后的事件，最后是 end。
			var seqs []string
			for _, ev := range evs[1 : len(evs)-1] {
				if ev.event != "ping" {
					seqs = append(seqs, ev.id)
				}
			}
			rr := s.curl(request{via: via, method: "GET", path: "/api/sessions/" + end.Session.ID + "/events?turn=" + end.Turn.ID, stream: true,
				headers: []string{"Accept: text/event-stream", "Last-Event-ID: " + seqs[0]}})
			var resumed []string
			revs := parseSSE(string(rr.body))
			for _, ev := range revs {
				if ev.event != "ping" && ev.event != "end" {
					resumed = append(resumed, ev.id)
				}
			}
			if rr.status != http.StatusOK || !slices.Equal(resumed, seqs[1:]) || len(revs) == 0 || revs[len(revs)-1].event != "end" {
				t.Errorf("续传：%s，事件 id = %v，期望 %v", rr, resumed, seqs[1:])
			}

			// 异步：202 和 Location，之后轮询到结束。
			var async apitypes.TurnResult
			ar := s.call(request{via: via, method: "POST", path: "/api/sessions", body: body("", "hello async")}, http.StatusAccepted, &async)
			if loc := ar.header.Get("Location"); loc != "/api/sessions/"+async.Session.ID {
				t.Errorf("Location = %q", loc)
			}
			if turn := s.waitFinished(via, async.Session.ID, async.Turn.ID); turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != "hello async" {
				t.Errorf("异步：%+v", turn)
			}

			// 取消：运行中的轮次和排在它后面的轮次一起取消。
			var slow apitypes.TurnResult
			s.call(request{via: via, method: "POST", path: "/api/sessions", body: body("", "scenario:slow")}, http.StatusAccepted, &slow)
			s.waitStatus(via, slow.Session.ID, slow.Turn.ID, apitypes.TurnRunning)
			var queued apitypes.TurnResult
			s.call(request{via: via, method: "POST", path: "/api/sessions/" + slow.Session.ID + "/turns", body: map[string]any{"prompt": "queued"}}, http.StatusAccepted, &queued)
			if queued.Turn.Status != apitypes.TurnQueued {
				t.Errorf("排队的轮次 = %+v", queued.Turn)
			}
			var canceled apitypes.CancelResult
			s.call(request{via: via, method: "POST", path: "/api/sessions/" + slow.Session.ID + "/cancel"}, http.StatusOK, &canceled)
			want := []string{slow.Turn.ID, queued.Turn.ID}
			got := slices.Clone(canceled.CanceledTurns)
			slices.Sort(want)
			slices.Sort(got)
			if !slices.Equal(got, want) {
				t.Errorf("canceled_turns = %v，期望 %v", canceled.CanceledTurns, want)
			}
			for _, id := range want {
				if turn := s.turn(via, slow.Session.ID, id); turn.Status != apitypes.TurnCanceled {
					t.Errorf("取消后的轮次 = %+v", turn)
				}
			}

			// 审批：ask 下的 edit-in 停在等待审批，允许后写入文件。
			var ask apitypes.TurnResult
			s.call(request{via: via, method: "POST", path: "/api/sessions?wait=1", body: body("ask", "scenario:edit-in")}, http.StatusOK, &ask)
			if ask.Turn.Status != apitypes.TurnAwaitingApproval || len(ask.PendingPermissions) != 1 {
				t.Fatalf("应停在等待审批：%+v", ask)
			}
			p := ask.PendingPermissions[0]
			var decided apitypes.Permission
			s.call(request{via: via, method: "POST", path: "/api/sessions/" + ask.Session.ID + "/permissions/" + p.ID,
				body: map[string]any{"optionId": optionOfKind(t, p, "allow_once")}}, http.StatusOK, &decided)
			if decided.Status != apitypes.PermissionResolved || deref(decided.DecidedBy) != apitypes.DecidedByUser {
				t.Errorf("审批结果 = %+v", decided)
			}
			file := filepath.Join(ws, "mock.txt")
			turn := s.waitFinished(via, ask.Session.ID, ask.Turn.ID)
			if turn.Status != apitypes.TurnSucceeded || !strings.HasPrefix(deref(turn.ResultText), "edit-in: allowed") {
				t.Errorf("审批后的轮次 = %+v", turn)
			}
			if _, err := os.Stat(file); err != nil {
				t.Errorf("允许后应写入 %s：%v", file, err)
			}
		})
	}
}
