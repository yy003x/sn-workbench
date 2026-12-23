package agents

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"sn-workbench/apps"
	"sn-workbench/apps/internal/config"
)

func TestEmbeddedRegistryParsesStrictly(t *testing.T) {
	reg, err := Parse(apps.AgentsYAML, "")
	if err != nil {
		t.Fatalf("内置注册表必须能按严格模式解析：%v", err)
	}
	if len(reg.Agents) == 0 {
		t.Fatal("内置注册表为空")
	}
	if _, ok := reg.Get(reg.Agents[0].ID); !ok {
		t.Error("Get 找不到第一个执行器")
	}
}

func TestLoadUsesAgentsFile(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "agents.yaml")
	if err := os.WriteFile(path, []byte(`
agents:
  - id: mock
    name: Mock
    command: node
    args: [/x/main.js]
    requires: []
    env: {pass: [SNW_X], set: {A: "1"}}
    modes:
      read-only: {acp_mode: plan, config: {}}
      ask: {acp_mode: default, config: {flag: true, level: 2}}
    sandboxed_exec: false
    isolation: full
    install_hint: make setup
    notes: ""
`), 0o600); err != nil {
		t.Fatal(err)
	}
	reg, err := Load(&config.Config{AgentsFile: path})
	if err != nil {
		t.Fatal(err)
	}
	if reg.Source != path || len(reg.Agents) != 1 || reg.Agents[0].Modes["read-only"].ACPMode != "plan" {
		t.Fatalf("注册表解析错误：%+v", reg)
	}
	if got := reg.IDs(); len(got) != 1 || got[0] != "mock" {
		t.Errorf("IDs = %v", got)
	}
}

func TestParseRejectsInvalid(t *testing.T) {
	cases := map[string]string{
		"id 不合法":            "agents: [{id: Bad_ID, name: x, command: c, isolation: full}]",
		"id 重复":             "agents: [{id: a, name: x, command: c, isolation: full}, {id: a, name: y, command: c, isolation: full}]",
		"缺 command":         "agents: [{id: a, name: x, isolation: full}]",
		"相对路径命令":            "agents: [{id: a, name: x, command: bin/c, isolation: full}]",
		"未知权限档":             "agents: [{id: a, name: x, command: c, isolation: full, modes: {yolo: {}}}]",
		"isolation":         "agents: [{id: a, name: x, command: c, isolation: none}]",
		"未知字段":              "agents: [{id: a, name: x, command: c, isolation: full, extra: 1}]",
		"env 名称":            "agents: [{id: a, name: x, command: c, isolation: full, env: {pass: [BAD-NAME]}}]",
		"config 非标量":        "agents: [{id: a, name: x, command: c, isolation: full, modes: {ask: {config: {k: [1]}}}}]",
		"session_meta 不是对象": "agents: [{id: a, name: x, command: c, isolation: full, session_meta: [1]}]",
	}
	for name, doc := range cases {
		if _, err := Parse([]byte(doc), "t.yaml"); err == nil {
			t.Errorf("%s：应当报错", name)
		}
	}
}

func TestResolveCommandOrder(t *testing.T) {
	root := t.TempDir()
	tsBin := filepath.Join(root, "agents", "typescript", "node_modules", ".bin")
	pyBin := filepath.Join(root, "agents", "python", ".venv", "bin")
	for _, d := range []string{tsBin, pyBin} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	mk := func(p string) {
		if err := os.WriteFile(p, []byte("#!/bin/sh\n"), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	mk(filepath.Join(tsBin, "both"))
	mk(filepath.Join(pyBin, "both"))
	mk(filepath.Join(pyBin, "py-only"))
	abs := filepath.Join(root, "abs-tool")
	mk(abs)

	noPath := func(string) (string, error) { return "", errors.New("not found") }
	inPath := func(name string) (string, error) { return "/usr/bin/" + name, nil }

	cases := []struct {
		cmd, want string
		look      LookPath
	}{
		{abs, abs, noPath},
		{"both", filepath.Join(tsBin, "both"), noPath},
		{"py-only", filepath.Join(pyBin, "py-only"), noPath},
		{"sh", "/usr/bin/sh", inPath},
	}
	for _, c := range cases {
		got, err := ResolveCommand(root, c.cmd, c.look)
		if err != nil || got != c.want {
			t.Errorf("ResolveCommand(%q) = %q, %v；应为 %q", c.cmd, got, err, c.want)
		}
	}
	if _, err := ResolveCommand(root, "missing", noPath); !errors.Is(err, ErrCommandNotFound) {
		t.Errorf("缺失的命令应返回 ErrCommandNotFound，得到 %v", err)
	}
	if _, err := ResolveCommand(root, filepath.Join(root, "nope"), noPath); err == nil {
		t.Error("不存在的绝对路径应报错")
	}
	if _, err := ResolveCommand(root, "rel/tool", noPath); err == nil || !strings.Contains(err.Error(), "绝对路径") {
		t.Errorf("带斜杠的相对路径应报错，得到 %v", err)
	}
}

func TestMissingRequires(t *testing.T) {
	look := func(name string) (string, error) {
		if name == "present" {
			return "/bin/present", nil
		}
		return "", errors.New("missing")
	}
	got := MissingRequires(Spec{Requires: []string{"present", "absent"}}, look)
	if len(got) != 1 || got[0] != "absent" {
		t.Errorf("MissingRequires = %v", got)
	}
}

// session_meta 是可选的对象，原样保留嵌套结构；权限档映射可以没有 acp_mode（只有 config）。
func TestParseSessionMetaAndConfigOnlyModes(t *testing.T) {
	reg, err := Parse([]byte(`
agents:
  - id: claude
    name: Claude Code
    command: claude-agent-acp
    env: {set: {CLAUDE_CODE_RESTRICTED: "1"}}
    session_meta: {claudeCode: {options: {allowDangerouslySkipPermissions: false}}}
    modes:
      read-only: {acp_mode: plan}
  - id: opencode
    name: OpenCode
    command: opencode
    args: [acp]
    modes:
      read-only: {config: {mode: plan}}
      workspace-write: {config: {mode: build}}
    isolation: partial
  - id: pi
    name: Pi
    command: pi-acp
    modes:
      read-only: {config: {}}
    isolation: partial
`), "t.yaml")
	if err == nil {
		t.Fatal("claude 缺 isolation，应当报错")
	}
	reg, err = Parse([]byte(`
agents:
  - id: claude
    name: Claude Code
    command: claude-agent-acp
    env: {set: {CLAUDE_CODE_RESTRICTED: "1"}}
    session_meta: {claudeCode: {options: {allowDangerouslySkipPermissions: false}}}
    modes:
      read-only: {acp_mode: plan}
    isolation: partial
  - id: opencode
    name: OpenCode
    command: opencode
    args: [acp]
    modes:
      read-only: {config: {mode: plan}}
      workspace-write: {config: {mode: build}}
    isolation: partial
  - id: pi
    name: Pi
    command: pi-acp
    modes:
      read-only: {config: {}}
    isolation: partial
`), "t.yaml")
	if err != nil {
		t.Fatal(err)
	}
	claude, _ := reg.Get("claude")
	data, err := json.Marshal(claude.SessionMeta)
	if err != nil || string(data) != `{"claudeCode":{"options":{"allowDangerouslySkipPermissions":false}}}` {
		t.Errorf("session_meta = %s, %v", data, err)
	}
	opencode, _ := reg.Get("opencode")
	if m := opencode.Modes["read-only"]; m.ACPMode != "" || m.Config["mode"] != "plan" {
		t.Errorf("opencode read-only = %+v", m)
	}
	pi, _ := reg.Get("pi")
	if pi.SessionMeta != nil || len(pi.Modes["read-only"].Config) != 0 {
		t.Errorf("pi = %+v", pi)
	}
}
