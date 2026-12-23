package apps

import (
	"regexp"
	"testing"

	"go.yaml.in/yaml/v3"
)

func TestEmbeddedDefaults(t *testing.T) {
	var cfg struct {
		Listen struct {
			TCP  string `yaml:"tcp"`
			Unix string `yaml:"unix"`
		} `yaml:"listen"`
		WorkspaceRoots []string `yaml:"workspace_roots"`
		AgentEnv       struct {
			Allow []string `yaml:"allow"`
		} `yaml:"agent_env"`
		Policy struct {
			AllowFullAccess bool `yaml:"allow_full_access"`
			AllowFetch      bool `yaml:"allow_fetch"`
		} `yaml:"policy"`
		Limits map[string]any `yaml:"limits"`
	}
	if err := yaml.Unmarshal(DefaultsYAML, &cfg); err != nil {
		t.Fatalf("defaults.yaml 解析失败：%v", err)
	}
	if cfg.Listen.TCP != "127.0.0.1:8790" {
		t.Errorf("listen.tcp = %q，应为 127.0.0.1:8790", cfg.Listen.TCP)
	}
	if len(cfg.WorkspaceRoots) == 0 {
		t.Error("workspace_roots 不能为空")
	}
	if cfg.Policy.AllowFullAccess || cfg.Policy.AllowFetch {
		t.Error("policy 的两个开关默认都应为 false")
	}
	allow := map[string]bool{}
	for _, name := range cfg.AgentEnv.Allow {
		allow[name] = true
	}
	for _, name := range []string{"HOME", "PATH", "NODE_USE_SYSTEM_CA"} {
		if !allow[name] {
			t.Errorf("agent_env.allow 缺少 %s", name)
		}
	}
	for _, key := range []string{"max_running_turns", "max_live_sessions", "max_queued_turns", "idle_timeout",
		"approval_timeout", "max_wait", "prompt_max_bytes", "request_max_bytes"} {
		if _, ok := cfg.Limits[key]; !ok {
			t.Errorf("limits 缺少 %s", key)
		}
	}
}

func TestEmbeddedAgents(t *testing.T) {
	var reg struct {
		Agents []struct {
			ID        string         `yaml:"id"`
			Name      string         `yaml:"name"`
			Command   string         `yaml:"command"`
			Modes     map[string]any `yaml:"modes"`
			Isolation string         `yaml:"isolation"`
		} `yaml:"agents"`
	}
	if err := yaml.Unmarshal(AgentsYAML, &reg); err != nil {
		t.Fatalf("agents.yaml 解析失败：%v", err)
	}
	idPattern := regexp.MustCompile(`^[a-z0-9-]+$`)
	seen := map[string]bool{}
	for _, a := range reg.Agents {
		if !idPattern.MatchString(a.ID) {
			t.Errorf("执行器 id %q 不合法", a.ID)
		}
		if seen[a.ID] {
			t.Errorf("执行器 id %q 重复", a.ID)
		}
		seen[a.ID] = true
		if a.Name == "" || a.Command == "" {
			t.Errorf("执行器 %s 缺少 name 或 command", a.ID)
		}
		if a.Isolation != "full" && a.Isolation != "partial" {
			t.Errorf("执行器 %s 的 isolation = %q", a.ID, a.Isolation)
		}
	}
	for _, id := range []string{"claude", "codex", "opencode", "pi"} {
		if !seen[id] {
			t.Errorf("注册表缺少执行器 %s", id)
		}
	}
}
