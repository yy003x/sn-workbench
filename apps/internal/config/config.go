// Package config 负责配置模型、默认值、配置文件的查找与合并、校验，以及数据目录里的各个文件。
//
// 配置的确定顺序：--config 参数、环境变量 SN_WORKBENCH_CONFIG、数据目录里的 config.yaml（存在时）、
// 内置的 apps/conf/defaults.yaml。只应用找到的第一个文件，文件里写了的字段覆盖默认值。
// 数据目录只能用 --data-dir 或 SN_WORKBENCH_HOME 指定，不写在配置文件里。
package config

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"go.yaml.in/yaml/v3"

	"sn-workbench/apps"
)

// 环境变量名。
const (
	EnvHome   = "SN_WORKBENCH_HOME"
	EnvConfig = "SN_WORKBENCH_CONFIG"
)

// MaxSocketPathBytes 是 Unix socket 路径的长度上限（macOS 的 sun_path 只有 104 字节）。
const MaxSocketPathBytes = 100

// Config 是生效的配置。yaml 字段来自内置默认值和配置文件；其余字段在 Load 时解析得出。
type Config struct {
	Listen         Listen   `yaml:"listen"`
	RootDir        string   `yaml:"root_dir"`
	WorkspaceRoots []string `yaml:"workspace_roots"`
	AgentsFile     string   `yaml:"agents_file"`
	AgentEnv       AgentEnv `yaml:"agent_env"`
	Policy         Policy   `yaml:"policy"`
	Limits         Limits   `yaml:"limits"`

	// DataDir 是数据目录的绝对路径。
	DataDir string `yaml:"-"`
	// Source 是实际应用的配置文件路径；只用内置默认值时为空。
	Source string `yaml:"-"`
	// SocketPath 是 Unix socket 的绝对路径（listen.unix 为空时取数据目录下的 workbench.sock）。
	SocketPath string `yaml:"-"`
}

// Listen 是监听设置。
type Listen struct {
	// TCP 为空表示不开 TCP；必须是 loopback 地址。
	TCP string `yaml:"tcp"`
	// Unix 为空表示 <数据目录>/workbench.sock。
	Unix string `yaml:"unix"`
}

// AgentEnv 是执行器环境变量的基础白名单。
type AgentEnv struct {
	Allow []string `yaml:"allow"`
}

// Policy 是权限策略开关。
type Policy struct {
	AllowFullAccess bool `yaml:"allow_full_access"`
	AllowFetch      bool `yaml:"allow_fetch"`
}

// Limits 是并发、超时和大小限制。
type Limits struct {
	MaxRunningTurns int      `yaml:"max_running_turns"`
	MaxLiveSessions int      `yaml:"max_live_sessions"`
	MaxQueuedTurns  int      `yaml:"max_queued_turns"`
	IdleTimeout     Duration `yaml:"idle_timeout"`
	ApprovalTimeout Duration `yaml:"approval_timeout"`
	MaxWait         Duration `yaml:"max_wait"`
	PromptMaxBytes  int64    `yaml:"prompt_max_bytes"`
	RequestMaxBytes int64    `yaml:"request_max_bytes"`
}

// LoadOptions 是加载配置所需的外部输入。
type LoadOptions struct {
	// DataDir 是已经确定的数据目录（绝对路径），见 ResolveDataDir。
	DataDir string
	// ConfigFlag 是 --config 参数的值。
	ConfigFlag string
	// Getenv 读取环境变量；为 nil 时用 os.Getenv。
	Getenv func(string) string
	// HomeDir 用来展开 ~；为空时用 os.UserHomeDir。
	HomeDir string
	// Executable 是可执行文件的路径，用来推出 root_dir 的默认值；为空时用 os.Executable。
	Executable string
}

// Load 按顺序找到配置文件，合并到内置默认值上，校验并解析各个路径。
func Load(opts LoadOptions) (*Config, error) {
	getenv := opts.Getenv
	if getenv == nil {
		getenv = os.Getenv
	}
	if opts.DataDir == "" || !filepath.IsAbs(opts.DataDir) {
		return nil, fmt.Errorf("数据目录必须是绝对路径：%q", opts.DataDir)
	}
	home := opts.HomeDir
	if home == "" {
		h, err := os.UserHomeDir()
		if err != nil {
			return nil, fmt.Errorf("无法确定用户主目录：%w", err)
		}
		home = h
	}

	cfg, err := Defaults()
	if err != nil {
		return nil, err
	}
	source, err := findConfigFile(opts.ConfigFlag, getenv(EnvConfig), opts.DataDir, home)
	if err != nil {
		return nil, err
	}
	if source != "" {
		data, err := os.ReadFile(source)
		if err != nil {
			return nil, fmt.Errorf("读取配置文件 %s 失败：%w", source, err)
		}
		if err := mergeYAML(cfg, data); err != nil {
			return nil, fmt.Errorf("配置文件 %s 无效：%w", source, err)
		}
	}
	cfg.Source = source
	cfg.DataDir = filepath.Clean(opts.DataDir)
	if err := cfg.resolve(home, opts.Executable); err != nil {
		if source != "" {
			return nil, fmt.Errorf("配置文件 %s 无效：%w", source, err)
		}
		return nil, fmt.Errorf("配置无效：%w", err)
	}
	return cfg, nil
}

// Defaults 返回内置默认配置（未解析路径，未校验）。
func Defaults() (*Config, error) {
	cfg := &Config{}
	if err := mergeYAML(cfg, apps.DefaultsYAML); err != nil {
		return nil, fmt.Errorf("内置默认配置无效：%w", err)
	}
	return cfg, nil
}

// findConfigFile 按 --config、SN_WORKBENCH_CONFIG、<数据目录>/config.yaml 的顺序返回第一个配置文件。
// 显式指定的文件必须存在；都没有时返回空字符串。
func findConfigFile(flagValue, envValue, dataDir, home string) (string, error) {
	for _, c := range []struct{ value, from string }{{flagValue, "--config"}, {envValue, EnvConfig}} {
		if c.value == "" {
			continue
		}
		p, err := absPath(c.value, home)
		if err != nil {
			return "", fmt.Errorf("%s：%w", c.from, err)
		}
		fi, err := os.Stat(p)
		if err != nil {
			return "", fmt.Errorf("%s 指定的配置文件不可用：%w", c.from, err)
		}
		if fi.IsDir() {
			return "", fmt.Errorf("%s 指定的配置文件 %s 是目录", c.from, p)
		}
		return p, nil
	}
	p := filepath.Join(dataDir, "config.yaml")
	if fi, err := os.Stat(p); err == nil && !fi.IsDir() {
		return p, nil
	}
	return "", nil
}

// mergeYAML 把 data 解码到 cfg 上：文件里写了的字段覆盖已有值，未知字段报错。
func mergeYAML(cfg *Config, data []byte) error {
	if len(bytes.TrimSpace(data)) == 0 {
		return nil
	}
	var probe map[string]any
	if err := yaml.Unmarshal(data, &probe); err != nil {
		return err
	}
	if _, ok := probe["data_dir"]; ok {
		return errors.New("data_dir 不能写在配置文件里，数据目录只能用 --data-dir 或 SN_WORKBENCH_HOME 指定")
	}
	dec := yaml.NewDecoder(bytes.NewReader(data))
	dec.KnownFields(true)
	if err := dec.Decode(cfg); err != nil && !errors.Is(err, io.EOF) {
		return err
	}
	return nil
}

var envNamePattern = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)

// resolve 校验各字段，展开 ~、解析符号链接，并填好派生字段。
func (c *Config) resolve(home, executable string) error {
	var errs []error
	addErr := func(format string, args ...any) { errs = append(errs, fmt.Errorf(format, args...)) }

	if c.Listen.TCP != "" {
		if err := ValidateLoopback(c.Listen.TCP); err != nil {
			addErr("listen.tcp：%v", err)
		}
	}

	if c.Listen.Unix == "" {
		c.SocketPath = filepath.Join(c.DataDir, "workbench.sock")
	} else if p, err := absPath(c.Listen.Unix, home); err != nil {
		addErr("listen.unix：%v", err)
	} else {
		c.SocketPath = p
	}
	if n := len(c.SocketPath); n > MaxSocketPathBytes {
		addErr("Unix socket 路径 %s 有 %d 字节，超过 %d 字节的上限：在配置里把 listen.unix 改成更短的路径", c.SocketPath, n, MaxSocketPathBytes)
	}

	if c.RootDir == "" {
		root, err := DefaultRootDir(executable)
		if err != nil {
			addErr("root_dir：%v", err)
		} else {
			c.RootDir = root
		}
	} else if p, err := absPath(c.RootDir, home); err != nil {
		addErr("root_dir：%v", err)
	} else {
		if real, err := filepath.EvalSymlinks(p); err == nil {
			p = real
		}
		c.RootDir = p
	}

	if len(c.WorkspaceRoots) == 0 {
		addErr("workspace_roots 不能为空")
	}
	roots := make([]string, 0, len(c.WorkspaceRoots))
	seen := map[string]bool{}
	for _, r := range c.WorkspaceRoots {
		p, err := absPath(r, home)
		if err != nil {
			addErr("workspace_roots：%v", err)
			continue
		}
		real, err := filepath.EvalSymlinks(p)
		if err != nil {
			addErr("workspace_roots：%s 不存在或无法访问（%v）", r, err)
			continue
		}
		fi, err := os.Stat(real)
		if err != nil || !fi.IsDir() {
			addErr("workspace_roots：%s 不是目录", r)
			continue
		}
		if !seen[real] {
			seen[real] = true
			roots = append(roots, real)
		}
	}
	c.WorkspaceRoots = roots

	if c.AgentsFile != "" {
		p, err := absPath(c.AgentsFile, home)
		if err != nil {
			addErr("agents_file：%v", err)
		} else {
			c.AgentsFile = p
		}
	}

	for _, name := range c.AgentEnv.Allow {
		if !envNamePattern.MatchString(name) {
			addErr("agent_env.allow：%q 不是合法的环境变量名", name)
		}
	}

	l := c.Limits
	for _, v := range []struct {
		name  string
		value int64
	}{
		{"limits.max_running_turns", int64(l.MaxRunningTurns)},
		{"limits.max_live_sessions", int64(l.MaxLiveSessions)},
		{"limits.max_queued_turns", int64(l.MaxQueuedTurns)},
		{"limits.prompt_max_bytes", l.PromptMaxBytes},
		{"limits.request_max_bytes", l.RequestMaxBytes},
	} {
		if v.value <= 0 {
			addErr("%s 必须大于 0，当前为 %d", v.name, v.value)
		}
	}
	for _, v := range []struct {
		name  string
		value Duration
	}{
		{"limits.idle_timeout", l.IdleTimeout},
		{"limits.approval_timeout", l.ApprovalTimeout},
		{"limits.max_wait", l.MaxWait},
	} {
		if v.value <= 0 {
			addErr("%s 必须大于 0", v.name)
		}
	}
	return errors.Join(errs...)
}

// ValidateLoopback 检查 TCP 监听地址是否为 loopback：127.0.0.0/8、::1 或 localhost，端口 0–65535。
func ValidateLoopback(addr string) error {
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		return fmt.Errorf("%q 不是 host:port 格式（%v）", addr, err)
	}
	if !isPort(port) {
		return fmt.Errorf("%q 的端口无效", addr)
	}
	if strings.EqualFold(host, "localhost") {
		return nil
	}
	ip := net.ParseIP(host)
	if ip == nil || !ip.IsLoopback() {
		return fmt.Errorf("%q 不是 loopback 地址，只允许 127.0.0.1、[::1] 或 localhost", addr)
	}
	return nil
}

func isPort(s string) bool {
	if s == "" || len(s) > 5 {
		return false
	}
	n := 0
	for _, r := range s {
		if r < '0' || r > '9' {
			return false
		}
		n = n*10 + int(r-'0')
	}
	return n <= 65535
}

// DefaultRootDir 返回 root_dir 的默认值：可执行文件（解析符号链接后）所在目录的上一级。
func DefaultRootDir(executable string) (string, error) {
	if executable == "" {
		exe, err := os.Executable()
		if err != nil {
			return "", fmt.Errorf("无法确定可执行文件的位置：%w", err)
		}
		executable = exe
	}
	if real, err := filepath.EvalSymlinks(executable); err == nil {
		executable = real
	}
	abs, err := filepath.Abs(executable)
	if err != nil {
		return "", err
	}
	return filepath.Dir(filepath.Dir(abs)), nil
}

// ExpandHome 把开头的 ~ 或 ~/ 展开为 home。
func ExpandHome(p, home string) string {
	if p == "~" {
		return home
	}
	if strings.HasPrefix(p, "~/") {
		return filepath.Join(home, p[2:])
	}
	return p
}

// absPath 展开 ~，要求结果是绝对路径，并做 Clean。
func absPath(p, home string) (string, error) {
	e := ExpandHome(p, home)
	if !filepath.IsAbs(e) {
		return "", fmt.Errorf("%q 必须是绝对路径或以 ~ 开头", p)
	}
	return filepath.Clean(e), nil
}
