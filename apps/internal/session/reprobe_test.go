//go:build unix

package session_test

// 探测缓存的自动刷新：执行器的模型列表会在服务运行期间变化（Claude 的 opus 别名一天内就变过）。

import (
	"context"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"sn-workbench/apps/internal/agents"
	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/store"
)

// waitProbed 等执行器的探测结果写进缓存，返回缓存的行。
func waitProbed(t *testing.T, h *harness, agent string) store.AgentProbe {
	t.Helper()
	deadline := time.Now().Add(waitTimeout)
	for {
		row, err := h.srv.App.Store.GetAgentProbe(context.Background(), agent)
		if err == nil && len(row.CapabilitiesJSON) > 0 {
			return row
		}
		if time.Now().After(deadline) {
			t.Fatalf("等 %s 的探测结果超时：%v", agent, err)
		}
		time.Sleep(20 * time.Millisecond)
	}
}

// ageProbe 把缓存里的探测时间往前推 2 个 ReprobeMinInterval，模拟服务已经运行了一段时间。
func ageProbe(t *testing.T, h *harness, agent string) {
	t.Helper()
	ctx := context.Background()
	row := waitProbed(t, h, agent)
	row.ProbedAt = row.ProbedAt.Add(-2 * agents.ReprobeMinInterval)
	if err := h.srv.App.Store.Write(ctx, func(tx *store.Tx) error { return tx.UpsertAgentProbe(ctx, row) }); err != nil {
		t.Fatal(err)
	}
}

// probeCount 返回假执行器在探测目录里收到的 session/new 次数，也就是这个执行器被探测的次数。
func probeCount(t *testing.T, log, agent string) int {
	t.Helper()
	n := 0
	for _, c := range fakeCalls(t, log, "session/new") {
		if c.Agent == agent && c.Dir == "in" && strings.Contains(string(c.Params), "probe-workspace") {
			n++
		}
	}
	return n
}

// cachedModels 返回 GET /api/agents 里执行器的模型取值（来自探测缓存）。
func cachedModels(t *testing.T, h *harness, agent string) []string {
	t.Helper()
	var list apitypes.AgentList
	h.call("GET", "/api/agents", nil, http.StatusOK, &list)
	for _, a := range list.Agents {
		if a.ID != agent {
			continue
		}
		for _, o := range a.ConfigOptions {
			if deref(o.Category) != "model" {
				continue
			}
			var out []string
			for _, v := range o.Options {
				out = append(out, v.Value)
			}
			return out
		}
	}
	return nil
}

// allowedValues 返回 invalid_option_value 的 detail 里「允许的取值：」之后的部分。
func allowedValues(detail string) string {
	_, after, _ := strings.Cut(detail, "允许的取值：")
	return after
}

func writeModels(t *testing.T, path string, models ...string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(strings.Join(models, "\n")+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
}

// 取值不在缓存的列表里：缓存还新时直接返回 400，不反复探测；缓存旧了先重新探测，新取值通过；
// 重新探测后仍然没有的取值返回 400，detail 列出最新的取值。PATCH 走同一个校验。
func TestSessionReprobeWhenValueNotCached(t *testing.T) {
	t.Parallel()
	h, log := newFakeHarness(t, nil)
	waitProbed(t, h, "fake")
	writeModels(t, fakeModelsFile(log), "fast", "smart", "genius")

	p := h.problem("POST", "/api/sessions", h.sessionBody("fake", "read-only", "hi", "model", "genius"), http.StatusBadRequest, apitypes.CodeInvalidOptionValue)
	if got := allowedValues(p.Detail); got != "fast、smart" {
		t.Errorf("缓存还新时不应重新探测，允许的取值应来自缓存：%q", p.Detail)
	}
	if n := probeCount(t, log, "fake"); n != 1 {
		t.Fatalf("探测了 %d 次，期望只有启动时的 1 次", n)
	}

	ageProbe(t, h, "fake")
	res := h.createWait(h.sessionBody("fake", "read-only", "hello", "model", "genius"))
	if res.Turn.Status != apitypes.TurnSucceeded || deref(res.Session.Model) != "genius" {
		t.Fatalf("会话 = %+v，轮次 = %+v", res.Session, res.Turn)
	}
	if n := probeCount(t, log, "fake"); n != 2 {
		t.Errorf("探测了 %d 次，期望 2 次", n)
	}
	if got := cachedModels(t, h, "fake"); !slices.Contains(got, "genius") {
		t.Errorf("缓存的模型取值 = %v，应包含 genius", got)
	}

	ageProbe(t, h, "fake")
	p = h.problem("POST", "/api/sessions", h.sessionBody("fake", "read-only", "hi", "model", "bogus"), http.StatusBadRequest, apitypes.CodeInvalidOptionValue)
	if got := allowedValues(p.Detail); got != "fast、smart、genius" {
		t.Errorf("detail 应列出重新探测后的取值：%q", p.Detail)
	}
	if n := probeCount(t, log, "fake"); n != 3 {
		t.Errorf("探测了 %d 次，期望 3 次", n)
	}

	writeModels(t, fakeModelsFile(log), "fast", "smart", "genius", "ultra")
	ageProbe(t, h, "fake")
	var s apitypes.Session
	h.call("PATCH", "/api/sessions/"+res.Session.ID, map[string]any{"model": "ultra"}, http.StatusOK, &s)
	if deref(s.Model) != "ultra" {
		t.Errorf("PATCH 后的会话 = %+v", s)
	}
	if n := probeCount(t, log, "fake"); n != 4 {
		t.Errorf("探测了 %d 次，期望 4 次", n)
	}
}

// 新会话的配置项和缓存不一致（执行器的模型列表变了）：缓存旧了时在后台重新探测；一致以后不再探测。
func TestSessionNewSessionRefreshesStaleProbe(t *testing.T) {
	t.Parallel()
	h, log := newFakeHarness(t, nil)
	ageProbe(t, h, "fake")
	writeModels(t, fakeModelsFile(log), "fast", "smart", "turbo")

	res := h.createWait(h.sessionBody("fake", "read-only", "hello", "model", "fast"))
	if res.Turn.Status != apitypes.TurnSucceeded {
		t.Fatalf("轮次 = %+v", res.Turn)
	}
	deadline := time.Now().Add(waitTimeout)
	for !slices.Contains(cachedModels(t, h, "fake"), "turbo") {
		if time.Now().After(deadline) {
			t.Fatalf("缓存没有刷新：%v", cachedModels(t, h, "fake"))
		}
		time.Sleep(20 * time.Millisecond)
	}

	ageProbe(t, h, "fake")
	h.createWait(h.sessionBody("fake", "read-only", "again", "model", "turbo"))
	// 带 model 的请求会先等进行中的探测结束（EnsureProbed），之后探测次数就确定了。
	h.createWait(h.sessionBody("fake", "read-only", "sync", "model", "fast"))
	if n := probeCount(t, log, "fake"); n != 2 {
		t.Errorf("探测了 %d 次，期望 2 次：启动时一次，发现列表变化后一次", n)
	}
}

// 某个工作区的配置项本来就和探测目录不同（比如项目自己的配置）：同样的差异只触发一次后台探测，
// 缓存仍然来自探测目录。
func TestSessionWorkspaceOptionsProbeOnce(t *testing.T) {
	t.Parallel()
	h, log := newFakeHarness(t, nil)
	ageProbe(t, h, "fake")
	writeModels(t, filepath.Join(h.srv.Workspace, ".fake-models"), "fast", "smart", "local")

	h.createWait(h.sessionBody("fake", "read-only", "one", "model", "fast"))
	h.createWait(h.sessionBody("fake", "read-only", "two", "model", "fast"))
	if n := probeCount(t, log, "fake"); n != 2 {
		t.Fatalf("探测了 %d 次，期望 2 次", n)
	}
	if got := cachedModels(t, h, "fake"); slices.Contains(got, "local") || !slices.Contains(got, "smart") {
		t.Errorf("缓存应来自探测目录：%v", got)
	}

	ageProbe(t, h, "fake")
	h.createWait(h.sessionBody("fake", "read-only", "three", "model", "fast"))
	h.createWait(h.sessionBody("fake", "read-only", "four", "model", "fast"))
	if n := probeCount(t, log, "fake"); n != 2 {
		t.Errorf("同样的差异又触发了探测：一共 %d 次", n)
	}
}
