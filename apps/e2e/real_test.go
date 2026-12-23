//go:build e2e

package e2e

import (
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"unicode/utf8"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
)

// realPrompt 是真实执行器冒烟用的指令。
const realPrompt = "用一句话说明这个目录里有什么"

// realChoice 是每个真实执行器用的便宜模型（取值见 docs/agents.json 和 docs/agents.md 的实测记录）。
type realChoice struct {
	// models 按优先顺序列出；第一个出现在探测结果里的会被使用。
	models []string
	// freeSuffix 不为空时，models 都不可用就取探测结果里第一个以它结尾的取值（OpenCode 的免费模型）。
	freeSuffix string
	effort     string
}

var realChoices = map[string]realChoice{
	"claude":   {models: []string{"haiku"}},
	"codex":    {models: []string{"gpt-6-luna"}, effort: "medium"}, // low 时实测不看目录就直接回答
	"opencode": {models: []string{"opencode/deepseek-v4.1-flash-free"}, freeSuffix: "-free"},
	"pi":       {models: []string{"openai-codex/gpt-6-luna"}, effort: "minimal"},
}

// 真实执行器（SNW_E2E_REAL=1，会产生费用）：内置注册表里的每个执行器，在它开放的最严档位下、在临时工作区里
// 执行「用一句话说明这个目录里有什么」，用便宜的模型。没装或没登录的执行器记为失败，不跳过。
// 服务用真实的 HOME（执行器要用本机的登录状态），数据目录是临时的。
func TestReal(t *testing.T) {
	if os.Getenv("SNW_E2E_REAL") != "1" {
		t.Skip("真实执行器会产生费用：设置 SNW_E2E_REAL=1 才运行")
	}
	s := newServer(t, serverOptions{realEnv: true, config: map[string]any{
		"policy": map[string]any{"allow_full_access": true}, // Pi 只开放 full-access
		"limits": map[string]any{"max_running_turns": 4},
	}})
	s.start()
	var agents apitypes.AgentList
	s.call(request{via: viaUnix, method: "GET", path: "/api/agents"}, http.StatusOK, &agents)
	if len(agents.Agents) == 0 {
		t.Fatal("注册表里没有执行器")
	}
	for _, a := range agents.Agents {
		t.Run(a.ID, func(t *testing.T) {
			t.Parallel()
			if !a.Available {
				t.Fatalf("%s 不可用：%s；安装提示：%s", a.ID, deref(a.UnavailableReason), deref(a.InstallHint))
			}
			if len(a.Modes) == 0 {
				t.Fatalf("%s 没有开放任何权限档", a.ID)
			}
			tier := a.Modes[0] // Modes 按从严到宽的顺序
			var probed apitypes.Agent
			s.call(request{via: viaUnix, method: "POST", path: "/api/agents/" + a.ID + "/probe"}, http.StatusOK, &probed)
			if probed.ProbeError != nil || probed.Capabilities == nil {
				t.Fatalf("%s 探测失败（没装好或没登录？）：%s", a.ID, deref(probed.ProbeError))
			}
			choice, ok := realChoices[a.ID]
			if !ok {
				t.Fatalf("没有为 %s 指定便宜的模型：在 realChoices 里补上", a.ID)
			}
			model := pickModel(t, probed, choice)
			ws := filepath.Join(s.ws, a.ID)
			writeSampleWorkspace(t, ws)
			body := map[string]any{"agent": a.ID, "workspace": ws, "mode": tier, "model": model, "prompt": realPrompt}
			if choice.effort != "" {
				body["effort"] = choice.effort
			}
			var res apitypes.TurnResult
			r := s.curl(request{via: viaUnix, method: "POST", path: "/api/sessions?wait=8m", body: body}) // 在 go test 默认的 10 分钟超时之前返回
			if r.status != http.StatusOK && r.status != http.StatusAccepted {
				t.Fatalf("%s：新建会话失败：%s", a.ID, r)
			}
			if err := json.Unmarshal(r.body, &res); err != nil {
				t.Fatalf("%s：响应无法解析：%v %s", a.ID, err, r.body)
			}
			turn := res.Turn
			text := strings.TrimSpace(deref(turn.ResultText))
			t.Logf("%s：模型 %s，档位 %s，状态 %s，stop_reason %s，用量 %s，会话 %s\n结果：%s",
				a.ID, model, tier, turn.Status, deref(turn.StopReason), string(turn.Usage), res.Session.ID, text)
			// 验收记录：这一轮调用了哪些工具、审批怎么决定的；失败时附上执行器 stderr 的最后几行。
			if lines := toolSummary(s.events(viaUnix, res.Session.ID), turn.ID); len(lines) > 0 {
				t.Logf("%s 的工具调用和审批：\n%s", a.ID, strings.Join(lines, "\n"))
			} else {
				t.Logf("%s 没有调用工具", a.ID)
			}
			if turn.Status != apitypes.TurnSucceeded {
				if log, err := s.paths().SessionStderrLog(res.Session.ID); err == nil {
					if data, err := os.ReadFile(log); err == nil {
						t.Logf("%s 的 stderr 日志（最后 2000 字节）：\n%s", a.ID, tail(data, 2000))
					}
				}
			}
			switch {
			case turn.Error != nil && turn.Error.Code == apitypes.ErrAgentAuthRequired:
				t.Errorf("%s 没有登录：%s", a.ID, turn.Error.Message)
			case turn.Status != apitypes.TurnSucceeded:
				t.Errorf("%s 的轮次是 %s：%+v（会话 %+v）", a.ID, turn.Status, turn.Error, res.Session.LastError)
			case text == "":
				t.Errorf("%s 的结果为空", a.ID)
			}
			if utf8.RuneCountInString(text) > 400 {
				t.Logf("%s 的结果超过 400 字，不像一句话", a.ID)
			}
			// 只记录、不判失败：便宜的模型有时不看目录就直接回答。
			if turn.Status == apitypes.TurnSucceeded && !strings.Contains(text, "hello.py") && !strings.Contains(text, "README") {
				t.Logf("注意：%s 的结果没有提到 hello.py 或 README.md，可能没有查看目录", a.ID)
			}
		})
	}
}

// pickModel 按优先顺序选探测结果里有的模型。
func pickModel(t *testing.T, a apitypes.Agent, c realChoice) string {
	t.Helper()
	var values []string
	for _, o := range a.ConfigOptions {
		if deref(o.Category) != "model" {
			continue
		}
		for _, v := range o.Options {
			values = append(values, v.Value)
		}
	}
	for _, m := range c.models {
		if slices.Contains(values, m) {
			return m
		}
	}
	if c.freeSuffix != "" {
		for _, v := range values {
			if strings.HasSuffix(v, c.freeSuffix) {
				return v
			}
		}
	}
	t.Fatalf("%s 的探测结果里没有预期的便宜模型 %v；可选：%v", a.ID, c.models, values)
	return ""
}

// writeSampleWorkspace 建一个有两个小文件的临时工作区。
func writeSampleWorkspace(t *testing.T, dir string) {
	t.Helper()
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	files := map[string]string{
		"README.md": "# 示例项目\n\n这是 sn-workbench 端到端测试用的临时目录，只有一个 Python 脚本。\n",
		"hello.py":  "print(\"hello, world\")\n",
	}
	for name, content := range files {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
	}
}

// toolSummary 概括一轮里执行器调用的工具（标题、类型、最终状态）和审批的决定。
func toolSummary(evs []apitypes.Event, turnID string) []string {
	type call struct{ title, kind, status string }
	calls := map[string]*call{}
	var order, out []string
	for _, ev := range evs {
		if deref(ev.TurnID) != turnID {
			continue
		}
		switch ev.Type {
		case events.AgentUpdate:
			var u struct {
				SessionUpdate string  `json:"sessionUpdate"`
				ToolCallID    string  `json:"toolCallId"`
				Title         *string `json:"title"`
				Kind          *string `json:"kind"`
				Status        *string `json:"status"`
			}
			if json.Unmarshal(ev.Data, &u) != nil || (u.SessionUpdate != "tool_call" && u.SessionUpdate != "tool_call_update") {
				continue
			}
			c := calls[u.ToolCallID]
			if c == nil {
				c = &call{}
				calls[u.ToolCallID] = c
				order = append(order, u.ToolCallID)
			}
			if u.Title != nil && *u.Title != "" {
				c.title = *u.Title
			}
			if u.Kind != nil {
				c.kind = *u.Kind
			}
			if u.Status != nil {
				c.status = *u.Status
			}
		case events.PermissionResolved:
			var p apitypes.Permission
			var tc struct {
				Title string `json:"title"`
				Kind  string `json:"kind"`
			}
			json.Unmarshal(ev.Data, &p)
			json.Unmarshal(p.ToolCall, &tc)
			out = append(out, fmt.Sprintf("审批：%s [%s] 由 %s 决定，选项 %s", short(tc.Title), tc.Kind, deref(p.DecidedBy), deref(p.DecisionOptionID)))
		}
	}
	for _, id := range order {
		c := calls[id]
		out = append(out, fmt.Sprintf("工具：%s [%s] → %s", short(c.title), c.kind, c.status))
	}
	return out
}

func short(s string) string {
	if r := []rune(s); len(r) > 120 {
		return string(r[:120]) + "…"
	}
	return s
}

func tail(data []byte, n int) string {
	if len(data) > n {
		data = data[len(data)-n:]
	}
	return strings.ToValidUTF8(string(data), "")
}
