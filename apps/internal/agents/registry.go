// Package agents 负责执行器注册表：读取 agents.yaml、校验、按查找顺序解析命令。
//
// T6 只提供注册表和命令解析（doctor 要用）；可用性检查、能力探测和缓存、
// GET /api/agents 等在会话层（T7）补充到本包。
package agents

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"

	"go.yaml.in/yaml/v3"

	"sn-workbench/apps"
	"sn-workbench/apps/internal/config"
)

// 服务层的四个权限档。
const (
	TierReadOnly       = "read-only"
	TierWorkspaceWrite = "workspace-write"
	TierAsk            = "ask"
	TierFullAccess     = "full-access"
)

// Tiers 按从严到宽的顺序列出全部权限档。
var Tiers = []string{TierReadOnly, TierWorkspaceWrite, TierAsk, TierFullAccess}

// Registry 是执行器注册表。
type Registry struct {
	Agents []Spec `yaml:"agents"`
	// Source 是注册表文件的路径；内置注册表为空。
	Source string `yaml:"-"`
}

// Spec 是注册表里一个执行器的条目，字段见执行计划 §5。
type Spec struct {
	ID            string              `yaml:"id"`
	Name          string              `yaml:"name"`
	Command       string              `yaml:"command"`
	Args          []string            `yaml:"args"`
	Requires      []string            `yaml:"requires"`
	Env           EnvSpec             `yaml:"env"`
	Modes         map[string]ModeSpec `yaml:"modes"`
	SandboxedExec bool                `yaml:"sandboxed_exec"`
	Isolation     string              `yaml:"isolation"`
	InstallHint   string              `yaml:"install_hint"`
	Notes         string              `yaml:"notes"`
	// SessionMeta 不为空时，作为 session/new、session/resume、session/load 的 _meta 原样发送
	// （例如 Claude 需要 claudeCode.options）。
	SessionMeta map[string]any `yaml:"session_meta"`
}

// EnvSpec 是执行器在 agent_env.allow 之外的环境变量设置。
type EnvSpec struct {
	// Pass 是额外透传的变量名。
	Pass []string `yaml:"pass"`
	// Set 是固定设置的变量。
	Set map[string]string `yaml:"set"`
}

// ModeSpec 是服务层权限档到执行器做法的映射。
type ModeSpec struct {
	// ACPMode 用 session/set_mode 设置；为空表示不设置。
	ACPMode string `yaml:"acp_mode"`
	// Config 的每一项用 session/set_config_option 设置，值是标量（字符串、布尔或数字）。
	Config map[string]any `yaml:"config"`
}

var idPattern = regexp.MustCompile(`^[a-z0-9-]+$`)
var envNamePattern = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)

// Load 读取 cfg 指定的注册表：agents_file 为空时用内置的 apps/conf/agents.yaml，否则整体替换。
func Load(cfg *config.Config) (*Registry, error) {
	if cfg.AgentsFile == "" {
		return Parse(apps.AgentsYAML, "")
	}
	data, err := os.ReadFile(cfg.AgentsFile)
	if err != nil {
		return nil, fmt.Errorf("读取执行器注册表 %s 失败：%w", cfg.AgentsFile, err)
	}
	return Parse(data, cfg.AgentsFile)
}

// Parse 解析并校验注册表；未知字段报错。
func Parse(data []byte, source string) (*Registry, error) {
	where := source
	if where == "" {
		where = "内置注册表"
	}
	var reg Registry
	dec := yaml.NewDecoder(bytes.NewReader(data))
	dec.KnownFields(true)
	if err := dec.Decode(&reg); err != nil && !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("%s 无效：%w", where, err)
	}
	reg.Source = source
	if err := reg.validate(); err != nil {
		return nil, fmt.Errorf("%s 无效：%w", where, err)
	}
	return &reg, nil
}

func (r *Registry) validate() error {
	var errs []error
	seen := map[string]bool{}
	for i, a := range r.Agents {
		at := fmt.Sprintf("agents[%d]", i)
		if a.ID != "" {
			at = a.ID
		}
		if !idPattern.MatchString(a.ID) {
			errs = append(errs, fmt.Errorf("%s：id %q 只能用 [a-z0-9-]+", at, a.ID))
		}
		if seen[a.ID] {
			errs = append(errs, fmt.Errorf("%s：id 重复", at))
		}
		seen[a.ID] = true
		if strings.TrimSpace(a.Name) == "" {
			errs = append(errs, fmt.Errorf("%s：缺少 name", at))
		}
		if a.Command == "" {
			errs = append(errs, fmt.Errorf("%s：缺少 command", at))
		} else if strings.ContainsRune(a.Command, '/') && !filepath.IsAbs(a.Command) {
			errs = append(errs, fmt.Errorf("%s：command %q 要么是绝对路径，要么是不带路径的命令名", at, a.Command))
		}
		for _, req := range a.Requires {
			if req == "" || strings.ContainsRune(req, '/') {
				errs = append(errs, fmt.Errorf("%s：requires 里的 %q 必须是不带路径的命令名", at, req))
			}
		}
		for _, name := range a.Env.Pass {
			if !envNamePattern.MatchString(name) {
				errs = append(errs, fmt.Errorf("%s：env.pass 里的 %q 不是合法的环境变量名", at, name))
			}
		}
		for name := range a.Env.Set {
			if !envNamePattern.MatchString(name) {
				errs = append(errs, fmt.Errorf("%s：env.set 里的 %q 不是合法的环境变量名", at, name))
			}
		}
		for tier, m := range a.Modes {
			if !slices.Contains(Tiers, tier) {
				errs = append(errs, fmt.Errorf("%s：modes 里的 %q 不是权限档，只能是 %s", at, tier, strings.Join(Tiers, "、")))
			}
			for k, v := range m.Config {
				switch v.(type) {
				case string, bool, int, int64, float64:
				default:
					errs = append(errs, fmt.Errorf("%s：modes.%s.config.%s 必须是标量", at, tier, k))
				}
			}
		}
		if len(a.SessionMeta) > 0 {
			if _, err := json.Marshal(a.SessionMeta); err != nil {
				errs = append(errs, fmt.Errorf("%s：session_meta 必须能编码为 JSON 对象（键都是字符串）：%v", at, err))
			}
		}
		if a.Isolation != "full" && a.Isolation != "partial" {
			errs = append(errs, fmt.Errorf("%s：isolation 只能是 full 或 partial，当前为 %q", at, a.Isolation))
		}
	}
	return errors.Join(errs...)
}

// Get 按 id 返回执行器条目。
func (r *Registry) Get(id string) (Spec, bool) {
	for _, a := range r.Agents {
		if a.ID == id {
			return a, true
		}
	}
	return Spec{}, false
}

// IDs 按注册表顺序返回全部执行器 id。
func (r *Registry) IDs() []string {
	ids := make([]string, len(r.Agents))
	for i, a := range r.Agents {
		ids[i] = a.ID
	}
	return ids
}

// LookPath 在 PATH 里查找命令；测试可以替换。
type LookPath func(file string) (string, error)

// ErrCommandNotFound 表示按查找顺序都没找到执行器命令。
var ErrCommandNotFound = errors.New("找不到执行器命令")

// ResolveCommand 按以下顺序查找执行器命令，返回可执行文件的绝对路径：
//  1. 绝对路径直接用；
//  2. <rootDir>/agents/typescript/node_modules/.bin/<command>；
//  3. <rootDir>/agents/python/.venv/bin/<command>；
//  4. PATH。
func ResolveCommand(rootDir, command string, lookPath LookPath) (string, error) {
	if lookPath == nil {
		lookPath = exec.LookPath
	}
	if command == "" {
		return "", fmt.Errorf("%w：命令为空", ErrCommandNotFound)
	}
	if filepath.IsAbs(command) {
		if isExecutable(command) {
			return command, nil
		}
		return "", fmt.Errorf("%w：%s 不存在或不可执行", ErrCommandNotFound, command)
	}
	if strings.ContainsRune(command, '/') {
		return "", fmt.Errorf("%w：%q 不是绝对路径，也不是命令名", ErrCommandNotFound, command)
	}
	if rootDir != "" {
		for _, dir := range CommandDirs(rootDir) {
			p := filepath.Join(dir, command)
			if isExecutable(p) {
				return p, nil
			}
		}
	}
	p, err := lookPath(command)
	if err != nil {
		return "", fmt.Errorf("%w：%s（在 root_dir 的 agents/ 和 PATH 里都没有）", ErrCommandNotFound, command)
	}
	if abs, err := filepath.Abs(p); err == nil {
		p = abs
	}
	return p, nil
}

// CommandDirs 返回 root_dir 下查找执行器命令的两个目录，顺序即查找顺序。
func CommandDirs(rootDir string) []string {
	return []string{
		filepath.Join(rootDir, "agents", "typescript", "node_modules", ".bin"),
		filepath.Join(rootDir, "agents", "python", ".venv", "bin"),
	}
}

// MissingRequires 返回 requires 里在 PATH 中找不到的命令。
func MissingRequires(spec Spec, lookPath LookPath) []string {
	if lookPath == nil {
		lookPath = exec.LookPath
	}
	var missing []string
	for _, req := range spec.Requires {
		if _, err := lookPath(req); err != nil {
			missing = append(missing, req)
		}
	}
	return missing
}

func isExecutable(p string) bool {
	fi, err := os.Stat(p)
	return err == nil && !fi.IsDir() && fi.Mode().Perm()&0o111 != 0
}
