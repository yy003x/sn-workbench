package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// newEnv 返回一个只认识给定键值的 Getenv。
func newEnv(kv map[string]string) func(string) string {
	return func(k string) string { return kv[k] }
}

func writeFile(t *testing.T, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
}

// realDir 返回解析符号链接后的临时目录（macOS 的 /var 是 /private/var 的链接）。
func realDir(t *testing.T) string {
	t.Helper()
	d, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return d
}

type loadFixture struct {
	home, data, exe string
}

func newFixture(t *testing.T) loadFixture {
	t.Helper()
	base := realDir(t)
	f := loadFixture{
		home: filepath.Join(base, "home"),
		data: filepath.Join(base, "data"),
		exe:  filepath.Join(base, "repo", "bin", "sn-workbench"),
	}
	for _, d := range []string{f.home, f.data, filepath.Dir(f.exe)} {
		if err := os.MkdirAll(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	return f
}

func (f loadFixture) load(t *testing.T, configFlag string, env map[string]string) (*Config, error) {
	t.Helper()
	return Load(LoadOptions{DataDir: f.data, ConfigFlag: configFlag, Getenv: newEnv(env), HomeDir: f.home, Executable: f.exe})
}

func TestLoadDefaults(t *testing.T) {
	f := newFixture(t)
	cfg, err := f.load(t, "", nil)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if cfg.Source != "" {
		t.Errorf("Source = %q，只用默认值时应为空", cfg.Source)
	}
	if cfg.Listen.TCP != "127.0.0.1:8790" {
		t.Errorf("listen.tcp = %q", cfg.Listen.TCP)
	}
	if want := filepath.Join(f.data, "workbench.sock"); cfg.SocketPath != want {
		t.Errorf("SocketPath = %q，应为 %q", cfg.SocketPath, want)
	}
	if want := filepath.Join(filepath.Dir(f.home), "repo"); cfg.RootDir != want {
		t.Errorf("RootDir = %q，应为可执行文件上一级 %q", cfg.RootDir, want)
	}
	if len(cfg.WorkspaceRoots) != 1 || cfg.WorkspaceRoots[0] != f.home {
		t.Errorf("WorkspaceRoots = %v，应为展开后的 ~", cfg.WorkspaceRoots)
	}
	if cfg.Limits.IdleTimeout.D() != 15*time.Minute || cfg.Limits.MaxWait.D() != 30*time.Minute {
		t.Errorf("时长解析错误：%v %v", cfg.Limits.IdleTimeout, cfg.Limits.MaxWait)
	}
	if cfg.Limits.RequestMaxBytes != 1048576 || cfg.Limits.MaxQueuedTurns != 10 {
		t.Errorf("limits = %+v", cfg.Limits)
	}
}

func TestLoadMergeOverridesOnlyWrittenFields(t *testing.T) {
	f := newFixture(t)
	ws := filepath.Join(f.home, "work")
	if err := os.Mkdir(ws, 0o700); err != nil {
		t.Fatal(err)
	}
	cfgPath := filepath.Join(f.home, "custom.yaml")
	writeFile(t, cfgPath, `
listen:
  tcp: ""
workspace_roots: ["~/work", "~"]
policy:
  allow_fetch: true
limits:
  idle_timeout: 90s
  max_queued_turns: 2
agent_env:
  allow: [HOME, PATH]
`)
	cfg, err := f.load(t, cfgPath, nil)
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if cfg.Source != cfgPath {
		t.Errorf("Source = %q", cfg.Source)
	}
	if cfg.Listen.TCP != "" {
		t.Errorf("listen.tcp 应被覆盖为空，得到 %q", cfg.Listen.TCP)
	}
	if cfg.Listen.Unix != "" || cfg.SocketPath != filepath.Join(f.data, "workbench.sock") {
		t.Errorf("listen.unix 不应改变：%q %q", cfg.Listen.Unix, cfg.SocketPath)
	}
	if got := cfg.WorkspaceRoots; len(got) != 2 || got[0] != ws || got[1] != f.home {
		t.Errorf("WorkspaceRoots = %v", got)
	}
	if !cfg.Policy.AllowFetch || cfg.Policy.AllowFullAccess {
		t.Errorf("policy = %+v", cfg.Policy)
	}
	if cfg.Limits.IdleTimeout.D() != 90*time.Second || cfg.Limits.MaxQueuedTurns != 2 {
		t.Errorf("覆盖的 limits 不对：%+v", cfg.Limits)
	}
	if cfg.Limits.ApprovalTimeout.D() != 10*time.Minute || cfg.Limits.MaxRunningTurns != 3 {
		t.Errorf("未写的 limits 应保持默认：%+v", cfg.Limits)
	}
	if strings.Join(cfg.AgentEnv.Allow, ",") != "HOME,PATH" {
		t.Errorf("agent_env.allow 写了就整体替换，得到 %v", cfg.AgentEnv.Allow)
	}
}

func TestConfigFileOrder(t *testing.T) {
	f := newFixture(t)
	flagFile := filepath.Join(f.home, "flag.yaml")
	envFile := filepath.Join(f.home, "env.yaml")
	dataFile := filepath.Join(f.data, "config.yaml")
	writeFile(t, flagFile, "limits: {max_running_turns: 1}\n")
	writeFile(t, envFile, "limits: {max_running_turns: 2}\n")
	writeFile(t, dataFile, "limits: {max_running_turns: 4}\n")

	cases := []struct {
		name string
		flag string
		env  map[string]string
		want int
		src  string
	}{
		{"flag 优先", flagFile, map[string]string{EnvConfig: envFile}, 1, flagFile},
		{"其次环境变量", "", map[string]string{EnvConfig: envFile}, 2, envFile},
		{"再次数据目录", "", nil, 4, dataFile},
	}
	for _, c := range cases {
		cfg, err := f.load(t, c.flag, c.env)
		if err != nil {
			t.Fatalf("%s：%v", c.name, err)
		}
		if cfg.Limits.MaxRunningTurns != c.want || cfg.Source != c.src {
			t.Errorf("%s：max_running_turns=%d source=%s", c.name, cfg.Limits.MaxRunningTurns, cfg.Source)
		}
	}
	if _, err := f.load(t, filepath.Join(f.home, "missing.yaml"), nil); err == nil {
		t.Error("--config 指向不存在的文件时应报错")
	}
}

func TestLoadRejectsInvalid(t *testing.T) {
	f := newFixture(t)
	long := "/tmp/" + strings.Repeat("s", MaxSocketPathBytes) + ".sock"
	cases := []struct {
		name, yaml, want string
	}{
		{"非 loopback 地址", "listen: {tcp: '0.0.0.0:8790'}", "loopback"},
		{"局域网地址", "listen: {tcp: '192.168.1.2:8790'}", "loopback"},
		{"主机名", "listen: {tcp: 'example.com:8790'}", "loopback"},
		{"缺端口", "listen: {tcp: '127.0.0.1'}", "host:port"},
		{"端口越界", "listen: {tcp: '127.0.0.1:70000'}", "端口"},
		{"socket 路径过长", "listen: {unix: '" + long + "'}", "超过 100 字节"},
		{"相对 socket 路径", "listen: {unix: 'rel.sock'}", "绝对路径"},
		{"根目录不存在", "workspace_roots: ['/nonexistent/snw-root']", "不存在"},
		{"根目录为空", "workspace_roots: []", "不能为空"},
		{"相对根目录", "workspace_roots: ['relative']", "绝对路径"},
		{"时长无效", "limits: {idle_timeout: soon}", "时长"},
		{"时长为 0", "limits: {max_wait: 0s}", "必须大于 0"},
		{"数字为 0", "limits: {max_running_turns: 0}", "必须大于 0"},
		{"未知字段", "listen: {tpc: '127.0.0.1:1'}", "tpc"},
		{"data_dir 不能写进配置", "data_dir: /tmp/x", "data_dir"},
		{"环境变量名无效", "agent_env: {allow: ['BAD-NAME']}", "环境变量名"},
	}
	for _, c := range cases {
		path := filepath.Join(f.home, "bad.yaml")
		writeFile(t, path, c.yaml+"\n")
		_, err := f.load(t, path, nil)
		if err == nil {
			t.Errorf("%s：应当报错", c.name)
			continue
		}
		if !strings.Contains(err.Error(), c.want) {
			t.Errorf("%s：错误信息 %q 应包含 %q", c.name, err, c.want)
		}
	}
}

func TestLoadAcceptsLoopbackVariants(t *testing.T) {
	for _, addr := range []string{"127.0.0.1:8790", "127.0.0.1:0", "[::1]:8790", "localhost:8790", "127.1.2.3:9"} {
		if err := ValidateLoopback(addr); err != nil {
			t.Errorf("%s 应当合法：%v", addr, err)
		}
	}
}

func TestDefaultSocketPathTooLong(t *testing.T) {
	f := newFixture(t)
	long := filepath.Join(f.home, strings.Repeat("d", 120))
	_, err := Load(LoadOptions{DataDir: long, Getenv: newEnv(nil), HomeDir: f.home, Executable: f.exe})
	if err == nil || !strings.Contains(err.Error(), "listen.unix") {
		t.Fatalf("数据目录太深时应提示改 listen.unix，得到 %v", err)
	}
}

func TestSymlinkedWorkspaceRootIsResolved(t *testing.T) {
	f := newFixture(t)
	target := filepath.Join(f.home, "target")
	link := filepath.Join(f.home, "link")
	if err := os.Mkdir(target, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(f.home, "c.yaml")
	writeFile(t, path, "workspace_roots: ['"+link+"']\nroot_dir: '"+link+"'\n")
	cfg, err := f.load(t, path, nil)
	if err != nil {
		t.Fatal(err)
	}
	if cfg.WorkspaceRoots[0] != target || cfg.RootDir != target {
		t.Errorf("符号链接应被解析：roots=%v root_dir=%s", cfg.WorkspaceRoots, cfg.RootDir)
	}
}

func TestResolveDataDir(t *testing.T) {
	home := "/home/u"
	got, err := ResolveDataDir("", newEnv(nil), home)
	if err != nil || got != filepath.Join(home, ".sn", "workbench") {
		t.Errorf("默认数据目录 = %q, %v", got, err)
	}
	got, _ = ResolveDataDir("", newEnv(map[string]string{EnvHome: "/srv/wb"}), home)
	if got != "/srv/wb" {
		t.Errorf("环境变量 = %q", got)
	}
	got, _ = ResolveDataDir("/flag/wb", newEnv(map[string]string{EnvHome: "/srv/wb"}), home)
	if got != "/flag/wb" {
		t.Errorf("--data-dir 应优先，得到 %q", got)
	}
	got, _ = ResolveDataDir("~/wb", newEnv(nil), home)
	if got != "/home/u/wb" {
		t.Errorf("~ 应展开，得到 %q", got)
	}
	got, _ = ResolveDataDir("rel", newEnv(nil), home)
	if !filepath.IsAbs(got) {
		t.Errorf("相对路径应转成绝对路径，得到 %q", got)
	}
}

func TestFormatDuration(t *testing.T) {
	for d, want := range map[time.Duration]string{
		15 * time.Minute:               "15m",
		time.Hour:                      "1h",
		90 * time.Minute:               "1h30m",
		90 * time.Second:               "1m30s",
		500 * time.Millisecond:         "500ms",
		time.Hour + 30*time.Second:     "1h0m30s",
		2*time.Hour + 15*time.Minute:   "2h15m",
		10*time.Minute + time.Second:   "10m1s",
		30*time.Minute + 0*time.Second: "30m",
	} {
		if got := FormatDuration(d); got != want {
			t.Errorf("FormatDuration(%v) = %q，应为 %q", d, got, want)
		}
	}
}
