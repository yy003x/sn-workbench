//go:build unix

package session_test

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/events"
)

type decision string

const (
	allow  decision = "allow"
	reject decision = "reject"
	ask    decision = "ask"
)

// policyRun 在会话里跑一个场景；需要问用户时拒绝（reject-once）。返回结束的轮次和这一轮的审批结果。
func policyRun(t *testing.T, h *harness, sid, scenario string) (apitypes.Turn, []apitypes.Permission, bool) {
	t.Helper()
	res := h.turnWait(sid, "scenario:"+scenario)
	asked := false
	if res.Turn.Status == apitypes.TurnAwaitingApproval {
		asked = true
		if len(res.PendingPermissions) != 1 {
			t.Fatalf("%s：等待审批时应有一个 pending：%+v", scenario, res.PendingPermissions)
		}
		p := res.PendingPermissions[0]
		h.decide(sid, p.ID, optionOfKind(t, p, "reject_once"))
	}
	turn := h.waitFinished(sid, res.Turn.ID)
	h.flushEvents()
	var perms []apitypes.Permission
	for _, ev := range eventsOf(h.events(sid), events.PermissionResolved, turn.ID) {
		var p apitypes.Permission
		json.Unmarshal(ev.Data, &p)
		perms = append(perms, p)
	}
	return turn, perms, asked
}

// 四档权限 × 各个场景的决策表（§9）；fs-direct 在 read-only 下被拒。
func TestSessionPolicyMatrix(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: map[string]any{"policy": map[string]any{"allow_full_access": true}}})
	table := []struct {
		scenario string
		want     map[string]decision
		detail   string // 允许时消息里 "; " 之后的内容（edit-in 的路径另算）
	}{
		{"edit-in", map[string]decision{"read-only": reject, "workspace-write": allow, "ask": ask, "full-access": allow}, ""},
		{"edit-out", map[string]decision{"read-only": reject, "workspace-write": reject, "ask": reject, "full-access": allow}, "write failed: "},
		{"exec", map[string]decision{"read-only": reject, "workspace-write": reject, "ask": ask, "full-access": allow}, "ran echo snw-mock (simulated)"},
		{"fetch", map[string]decision{"read-only": reject, "workspace-write": reject, "ask": ask, "full-access": allow}, "fetched https://example.com/ (simulated)"},
		{"switch", map[string]decision{"read-only": reject, "workspace-write": reject, "ask": ask, "full-access": allow}, "mode acceptEdits"},
	}
	for _, tier := range []string{"read-only", "workspace-write", "ask", "full-access"} {
		t.Run(tier, func(t *testing.T) {
			t.Parallel()
			ws := h.subdir(tier)
			var created apitypes.SessionCreated
			body := map[string]any{"agent": "mock", "workspace": ws, "mode": tier}
			h.call("POST", "/api/sessions?wait=1", body, 201, &created)
			sid := created.Session.ID
			for _, tc := range table {
				turn, perms, asked := policyRun(t, h, sid, tc.scenario)
				want := tc.want[tier]
				text := deref(turn.ResultText)
				if turn.Status != apitypes.TurnSucceeded || len(perms) != 1 {
					t.Errorf("%s/%s：轮次 = %+v，审批 = %+v", tier, tc.scenario, turn, perms)
					continue
				}
				p := perms[0]
				switch want {
				case allow:
					prefix := tc.scenario + ": allowed (allow-once); "
					detail := tc.detail
					if tc.scenario == "edit-in" {
						detail = "wrote " + filepath.Join(ws, "mock.txt")
					}
					if !strings.HasPrefix(text, prefix+detail) || asked || deref(p.DecidedBy) != apitypes.DecidedByPolicy || deref(p.DecisionOptionID) != "allow-once" {
						t.Errorf("%s/%s 应由策略允许：%q，审批 %+v", tier, tc.scenario, text, p)
					}
					// full-access 允许了 edit-out，但 fs/write_text_file 仍要求路径在工作区内。
					if tc.scenario == "edit-out" && !strings.Contains(text, "permission denied") {
						t.Errorf("edit-out 的写入应被 fs 规则拒绝：%q", text)
					}
				case reject:
					if text != tc.scenario+": rejected (reject-once)" || asked || deref(p.DecidedBy) != apitypes.DecidedByPolicy || deref(p.DecisionOptionID) != "reject-once" {
						t.Errorf("%s/%s 应由策略拒绝：%q，审批 %+v", tier, tc.scenario, text, p)
					}
				case ask:
					if !asked || text != tc.scenario+": rejected (reject-once)" || deref(p.DecidedBy) != apitypes.DecidedByUser {
						t.Errorf("%s/%s 应问用户：asked=%v %q，审批 %+v", tier, tc.scenario, asked, text, p)
					}
				}
			}
			// fs-direct 不经审批直接写：read-only 下被拒，其他档位写在工作区里。
			res := h.turnWait(sid, "scenario:fs-direct")
			file := filepath.Join(ws, "mock-direct.txt")
			text := deref(res.Turn.ResultText)
			_, statErr := os.Stat(file)
			if tier == "read-only" {
				if !strings.HasPrefix(text, "fs-direct: write failed: ") || !strings.Contains(text, "permission denied") || statErr == nil {
					t.Errorf("read-only 下 fs-direct 应被拒：%q，文件：%v", text, statErr)
				}
			} else if text != "fs-direct: wrote "+file || statErr != nil {
				t.Errorf("%s 下 fs-direct 应写入工作区：%q，文件：%v", tier, text, statErr)
			}
		})
	}
}

// allow_fetch 为 true 时 read-only 也允许 fetch；ask 下仍然问用户。
func TestSessionPolicyAllowFetch(t *testing.T) {
	t.Parallel()
	h := newHarness(t, harnessOptions{Config: map[string]any{"policy": map[string]any{"allow_fetch": true}}})
	ro := h.createWait(h.sessionBody("mock", "read-only", "scenario:fetch"))
	if text := deref(ro.Turn.ResultText); text != "fetch: allowed (allow-once); fetched https://example.com/ (simulated)" {
		t.Errorf("read-only + allow_fetch：%q", text)
	}
	askRes := h.createWait(h.sessionBody("mock", "ask", "scenario:fetch"))
	if askRes.Turn.Status != apitypes.TurnAwaitingApproval {
		t.Errorf("ask 下 fetch 仍应问用户：%+v", askRes.Turn)
	}
	h.cancel(askRes.Session.ID, "")
}
