//go:build unix

package launch_test

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"sn-workbench/apps/internal/launch"
	"sn-workbench/apps/internal/testutil"
)

func TestMain(m *testing.M) { os.Exit(testutil.RunMain(m)) }

// stubMainJS 把收到的参数、脚本路径和 SN_WORKBENCH_HOME 以一行 JSON 写到 stderr，以 7 退出。
const stubMainJS = `process.stderr.write(JSON.stringify({argv: process.argv.slice(2), script: process.argv[1], home: process.env.SN_WORKBENCH_HOME}) + "\n");
process.exit(7);
`

type fixture struct {
	t       *testing.T
	bin     string
	root    string
	dataDir string
	env     []string
}

func newFixture(t *testing.T, withDist bool) *fixture {
	t.Helper()
	base := testutil.ShortTempDir(t)
	f := &fixture{t: t, bin: testutil.Binary(t), root: filepath.Join(base, "root"), dataDir: filepath.Join(base, "data")}
	home, ws := filepath.Join(base, "home"), filepath.Join(base, "ws")
	for _, d := range []string{home, ws, f.root} {
		os.MkdirAll(d, 0o755)
	}
	if withDist {
		for _, rel := range []string{"clients/terminal/dist/main.js", "clients/editor/dist/main.js"} {
			p := filepath.Join(f.root, rel)
			os.MkdirAll(filepath.Dir(p), 0o755)
			if err := os.WriteFile(p, []byte(stubMainJS), 0o644); err != nil {
				t.Fatal(err)
			}
		}
	}
	cfg := testutil.BaseConfig(t, false, ws)
	cfg["root_dir"] = f.root
	testutil.WriteConfig(t, f.dataDir, cfg)
	f.env = testutil.Env(home)
	t.Cleanup(func() {
		cmd := exec.Command(f.bin, "--data-dir", f.dataDir, "stop")
		cmd.Env = f.env
		cmd.Run()
	})
	return f
}

func (f *fixture) run(env []string, args ...string) (stdout, stderr []byte, code int) {
	f.t.Helper()
	cmd := exec.Command(f.bin, append([]string{"--data-dir", f.dataDir}, args...)...)
	cmd.Env = env
	var so, se bytes.Buffer
	cmd.Stdout, cmd.Stderr = &so, &se
	err := cmd.Run()
	if err != nil {
		var exitErr *exec.ExitError
		if !errors.As(err, &exitErr) {
			f.t.Fatalf("运行失败：%v", err)
		}
		code = exitErr.ExitCode()
	}
	return so.Bytes(), se.Bytes(), code
}

type stubReport struct {
	Argv   []string `json:"argv"`
	Script string   `json:"script"`
	Home   string   `json:"home"`
}

func parseReport(t *testing.T, stderr []byte) stubReport {
	t.Helper()
	for _, line := range strings.Split(string(stderr), "\n") {
		if strings.HasPrefix(line, `{"argv"`) {
			var r stubReport
			if err := json.Unmarshal([]byte(line), &r); err != nil {
				t.Fatal(err)
			}
			return r
		}
	}
	t.Fatalf("桩程序没有输出：%s", stderr)
	return stubReport{}
}

// TestLaunchExecsNode：参数原样传递，SN_WORKBENCH_HOME 是数据目录的绝对路径，launch 不往 stdout 写任何字节，
// 退出码来自 node（syscall.Exec 接管了进程）。服务不在运行时先自动启动。
func TestLaunchExecsNode(t *testing.T) {
	if _, err := exec.LookPath("node"); err != nil {
		t.Skip("没有 node")
	}
	f := newFixture(t, true)
	cases := []struct {
		sub    string
		args   []string
		want   []string
		script string
	}{
		{"tui", []string{"a", "b c", "--flag", "-x=1", ""}, []string{"tui", "a", "b c", "--flag", "-x=1", ""}, "clients/terminal/dist/main.js"},
		{"run", []string{"--json", "看看当前项目实现了什么"}, []string{"run", "--json", "看看当前项目实现了什么"}, "clients/terminal/dist/main.js"},
		{"acp", []string{"--verbose"}, []string{"--verbose"}, "clients/editor/dist/main.js"},
		{"acp", nil, []string{}, "clients/editor/dist/main.js"},
	}
	for i, c := range cases {
		stdout, stderr, code := f.run(f.env, append([]string{c.sub}, c.args...)...)
		if len(stdout) != 0 {
			t.Errorf("%s：launch 往 stdout 写了 %d 字节：%q", c.sub, len(stdout), stdout)
		}
		if code != 7 {
			t.Fatalf("%s：退出码 = %d，应为桩程序的 7；stderr=%s", c.sub, code, stderr)
		}
		r := parseReport(t, stderr)
		if strings.Join(r.Argv, "\x00") != strings.Join(c.want, "\x00") || len(r.Argv) != len(c.want) {
			t.Errorf("%s：参数 = %q，应为 %q", c.sub, r.Argv, c.want)
		}
		if r.Script != filepath.Join(f.root, c.script) {
			t.Errorf("%s：脚本 = %s", c.sub, r.Script)
		}
		if r.Home != f.dataDir || !filepath.IsAbs(r.Home) {
			t.Errorf("%s：SN_WORKBENCH_HOME = %q，应为 %q", c.sub, r.Home, f.dataDir)
		}
		started := strings.Contains(string(stderr), "已启动")
		if i == 0 && !started {
			t.Errorf("服务不在运行时应先启动：%s", stderr)
		}
		if i > 0 && started {
			t.Errorf("服务已在运行时不应再启动：%s", stderr)
		}
	}
	// 自动启动的服务在运行。
	cmd := exec.Command(f.bin, "--data-dir", f.dataDir, "status")
	cmd.Env = f.env
	if err := cmd.Run(); err != nil {
		t.Errorf("launch 之后服务应在运行：%v", err)
	}
}

func TestLaunchWithoutBuild(t *testing.T) {
	f := newFixture(t, false)
	for _, sub := range []string{"tui", "run", "acp"} {
		stdout, stderr, code := f.run(f.env, sub, "x")
		if code != 2 || len(stdout) != 0 || !strings.Contains(string(stderr), "未构建：先运行 make build") {
			t.Errorf("%s 缺少 main.js：退出码 %d stdout=%q stderr=%s", sub, code, stdout, stderr)
		}
	}
	// 没有拉起服务。
	if _, err := os.Stat(filepath.Join(f.dataDir, "server.pid")); !errors.Is(err, os.ErrNotExist) {
		t.Error("main.js 缺失时不应启动服务")
	}
}

func TestLaunchWithoutNode(t *testing.T) {
	f := newFixture(t, true)
	empty := t.TempDir()
	var env []string
	for _, kv := range f.env {
		if !strings.HasPrefix(kv, "PATH=") {
			env = append(env, kv)
		}
	}
	env = append(env, "PATH="+empty)
	stdout, stderr, code := f.run(env, "tui")
	if code != 2 || len(stdout) != 0 || !strings.Contains(string(stderr), "找不到 node") {
		t.Errorf("没有 node：退出码 %d stdout=%q stderr=%s", code, stdout, stderr)
	}
}

func TestRunUsesInjectedExec(t *testing.T) {
	root := filepath.Join(testutil.ShortTempDir(t), "root")
	p := filepath.Join(root, "clients/editor/dist/main.js")
	os.MkdirAll(filepath.Dir(p), 0o755)
	os.WriteFile(p, []byte(stubMainJS), 0o644)
	// 进程内启动服务（同一个数据目录），launch 应直接使用它，不再执行 start。
	var gotArgv, gotEnv []string
	var stderr bytes.Buffer
	srv := testutil.StartServer(t, testutil.ServerOptions{Config: map[string]any{"root_dir": root}})
	code := launch.Run(launch.Env{
		DataDir: srv.DataDir, Stderr: &stderr, HomeDir: srv.Home, Getenv: func(string) string { return "" },
		Environ:  func() []string { return []string{"A=1", "SN_WORKBENCH_HOME=/old"} },
		LookPath: func(string) (string, error) { return "/fake/node", nil },
		Exec: func(argv0 string, argv, envv []string) error {
			gotArgv, gotEnv = append([]string{argv0}, argv...), envv
			return errors.New("模拟失败")
		},
	}, "acp", []string{"--x"})
	if code != 1 {
		t.Errorf("Exec 失败时退出码 = %d", code)
	}
	want := []string{"/fake/node", "node", p, "--x"}
	if strings.Join(gotArgv, " ") != strings.Join(want, " ") {
		t.Errorf("argv = %q，应为 %q", gotArgv, want)
	}
	if strings.Join(gotEnv, " ") != "A=1 SN_WORKBENCH_HOME="+srv.DataDir {
		t.Errorf("env = %q", gotEnv)
	}
	if strings.Contains(stderr.String(), "已启动") {
		t.Errorf("服务已在运行时不应再启动：%s", stderr.String())
	}
}
