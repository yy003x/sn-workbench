package agents

import (
	"path/filepath"
	"testing"
	"time"

	"sn-workbench/apps/internal/acpclient"
	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/store"
)

func TestAutomaticProbeRetriesEmptySignatureAfterFailure(t *testing.T) {
	dir := t.TempDir()
	db, err := store.Open(t.Context(), filepath.Join(dir, "test.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	const id = "unavailable"
	c := NewCatalog(CatalogOptions{
		Config: &config.Config{}, Store: db, Paths: config.NewPaths(dir),
		Registry: &Registry{Agents: []Spec{{ID: id, Command: "/usr/bin/false"}}},
	})
	defer c.Close(t.Context())
	cache := &ProbeInfo{
		ProbedAt: store.Now().Add(-2 * ReprobeMinInterval), Available: true,
		Capabilities: &acpclient.Capabilities{}, ConfigOptions: []acpclient.ConfigOption{{ID: "model"}},
	}
	if err := c.saveProbe(id, cache); err != nil {
		t.Fatal(err)
	}
	// 移除最后一项会产生空签名，不能误判为已经探测过。
	c.NoteSessionOptions(id, nil)
	c.wg.Wait()
	if _, ok := c.noted[id]; ok || c.failedAt[id].IsZero() {
		t.Fatal("失败的自动探测不应登记为成功")
	}
	if got, err := c.Cached(t.Context(), id); err != nil || !got.OK() || len(got.ConfigOptions) != 1 {
		t.Fatalf("失败后应保留原缓存：%+v，%v", got, err)
	}
	c.failedAt[id] = time.Now().Add(-2 * ReprobeMinInterval)
	c.NoteSessionOptions(id, nil)
	c.wg.Wait()
	if time.Since(c.failedAt[id]) >= ReprobeMinInterval {
		t.Fatal("相同签名在刷新间隔之后应重试")
	}
}
