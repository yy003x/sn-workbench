//go:build unix

package supervisor

import (
	"bufio"
	"context"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

func startSh(t *testing.T, script string, env []string, mutate func(*Spec)) *Process {
	t.Helper()
	spec := Spec{Path: "/bin/sh", Args: []string{"-c", script}, Dir: t.TempDir(), Env: env}
	if mutate != nil {
		mutate(&spec)
	}
	p, err := Start(spec)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		p.Signal(syscall.SIGKILL)
		<-p.Exited()
	})
	return p
}

// TestEnvWhitelist 用 sh -c 夹具确认子进程只拿到白名单内的变量：
// agent_env.allow 里的、注册表 env.pass 里的、env.set 设置的，其他一律没有。
func TestEnvWhitelist(t *testing.T) {
	base := []string{
		"HOME=/home/u", "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
		"ANTHROPIC_API_KEY=sk-secret", "OPENAI_API_KEY=sk-other", "CLAUDECODE=1", "CODEX_SANDBOX=x",
		"SNW_PASS_ME=passed", "SNW_NOT_LISTED=nope", "NODE_USE_SYSTEM_CA=0",
	}
	allow := []string{"HOME", "PATH", "LANG", "TERM", "NODE_USE_SYSTEM_CA"}
	env := BuildEnv(base, allow, []string{"SNW_PASS_ME"}, map[string]string{"SNW_SET": "fixed", "NODE_USE_SYSTEM_CA": "1"})

	p := startSh(t, "env", env, nil)
	out, _ := io.ReadAll(p.Stdout)
	if _, err := p.Wait(); err != nil {
		t.Fatalf("sh 退出失败：%v", err)
	}
	got := map[string]string{}
	for line := range strings.Lines(string(out)) {
		name, value, _ := strings.Cut(strings.TrimRight(line, "\n"), "=")
		got[name] = value
	}
	// sh 自己会加上 PWD、SHLVL、_ 等变量。
	shellAdded := map[string]bool{"PWD": true, "OLDPWD": true, "SHLVL": true, "_": true}
	want := map[string]string{"HOME": "/home/u", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "SNW_PASS_ME": "passed", "SNW_SET": "fixed", "NODE_USE_SYSTEM_CA": "1"}
	for name, value := range want {
		if got[name] != value {
			t.Errorf("%s = %q，应为 %q", name, got[name], value)
		}
	}
	for name := range got {
		if _, ok := want[name]; !ok && !shellAdded[name] {
			t.Errorf("子进程不应拿到 %s", name)
		}
	}
	if strings.Contains(string(out), "sk-secret") {
		t.Error("API key 泄露给了子进程")
	}
}

func TestNilEnvDoesNotInherit(t *testing.T) {
	t.Setenv("SNW_SHOULD_NOT_LEAK", "1")
	p := startSh(t, "env", nil, nil)
	out, _ := io.ReadAll(p.Stdout)
	p.Wait()
	if strings.Contains(string(out), "SNW_SHOULD_NOT_LEAK") {
		t.Error("Env 为 nil 时不应继承父进程的环境")
	}
}

func TestBuildEnvSortedAndNames(t *testing.T) {
	env := BuildEnv([]string{"B=2", "A=1", "C=3", "A=dup", "noequals"}, []string{"A", "B"}, nil, map[string]string{"Z": "9"})
	if strings.Join(env, " ") != "A=1 B=2 Z=9" {
		t.Errorf("BuildEnv = %v", env)
	}
	if strings.Join(EnvNames(env), ",") != "A,B,Z" {
		t.Errorf("EnvNames = %v", EnvNames(env))
	}
}

func TestStdioAndStderrLog(t *testing.T) {
	logPath := filepath.Join(t.TempDir(), "ses_x.stderr.log")
	var mu sync.Mutex
	var hooked []string
	p := startSh(t, `while read line; do echo "out:$line"; echo "err:$line" >&2; done; echo "token=supersecretvalue123" >&2`, []string{"PATH=/usr/bin:/bin"}, func(s *Spec) {
		s.StderrLog = logPath
		s.StderrLines = 3
		s.OnStderr = func(line string) {
			mu.Lock()
			hooked = append(hooked, line)
			mu.Unlock()
		}
	})
	r := bufio.NewReader(p.Stdout)
	for _, msg := range []string{"a", "b", "c", "d"} {
		if _, err := io.WriteString(p.Stdin, msg+"\n"); err != nil {
			t.Fatal(err)
		}
		line, err := r.ReadString('\n')
		if err != nil || line != "out:"+msg+"\n" {
			t.Fatalf("stdout = %q, %v", line, err)
		}
	}
	p.CloseStdin()
	if _, err := p.Wait(); err != nil {
		t.Fatalf("退出失败：%v", err)
	}
	tail := p.StderrTail(0)
	if strings.Join(tail, "|") != "err:c|err:d|token=[REDACTED]" {
		t.Errorf("StderrTail = %q（只保留最近 3 行，且已脱敏）", tail)
	}
	if got := p.StderrTail(1); len(got) != 1 || got[0] != "token=[REDACTED]" {
		t.Errorf("StderrTail(1) = %q", got)
	}
	data, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatal(err)
	}
	if string(data) != "err:a\nerr:b\nerr:c\nerr:d\ntoken=[REDACTED]\n" {
		t.Errorf("stderr 日志 = %q", data)
	}
	if fi, _ := os.Stat(logPath); fi.Mode().Perm() != 0o600 {
		t.Errorf("stderr 日志权限 = %#o", fi.Mode().Perm())
	}
	mu.Lock()
	defer mu.Unlock()
	if len(hooked) != 5 || hooked[4] != "token=[REDACTED]" {
		t.Errorf("OnStderr 收到 %q", hooked)
	}
	if rec := p.Record(); rec.PID != p.PID() || rec.PGID != p.PID() || !strings.HasPrefix(rec.Command, "/bin/sh -c while read line;") {
		t.Errorf("Record = %+v", rec)
	}
}

// TestTerminateKillsWholeGroup 确认终止会结束整个进程组，包括子进程留下的后台进程。
func TestTerminateKillsWholeGroup(t *testing.T) {
	p := startSh(t, "sleep 300 & sleep 300 & wait", []string{"PATH=/usr/bin:/bin"}, nil)
	waitGroupSize(t, p.PGID(), 3)
	start := time.Now()
	p.Terminate(5 * time.Second)
	if GroupAlive(p.PGID()) {
		t.Fatal("Terminate 之后进程组仍然存在")
	}
	if d := time.Since(start); d > 4*time.Second {
		t.Errorf("SIGTERM 就能结束的进程组用了 %v", d)
	}
	if st := p.ExitState(); st == nil || st.Sys().(syscall.WaitStatus).Signal() != syscall.SIGTERM {
		t.Errorf("退出状态应为被 SIGTERM 结束：%v", st)
	}
}

// TestTerminateEscalatesToSIGKILL：忽略 SIGTERM 的进程组在 grace 之后被 SIGKILL。
func TestTerminateEscalatesToSIGKILL(t *testing.T) {
	p := startSh(t, `trap "" TERM; sleep 300 & wait`, []string{"PATH=/usr/bin:/bin"}, nil)
	waitGroupSize(t, p.PGID(), 2)
	start := time.Now()
	p.Terminate(300 * time.Millisecond)
	if GroupAlive(p.PGID()) {
		t.Fatal("SIGKILL 之后进程组仍然存在")
	}
	if d := time.Since(start); d < 300*time.Millisecond {
		t.Errorf("应先等 grace 再 SIGKILL，只用了 %v", d)
	}
}

func TestStopClosesStdinFirst(t *testing.T) {
	p := startSh(t, "cat >/dev/null", []string{"PATH=/usr/bin:/bin"}, nil)
	start := time.Now()
	p.Stop(3*time.Second, 3*time.Second)
	if st := p.ExitState(); st == nil || !st.Success() {
		t.Errorf("关闭 stdin 后 cat 应正常退出：%v", st)
	}
	if time.Since(start) > 2*time.Second {
		t.Error("Stop 不应等满 grace")
	}
}

// TestStopContext：正常情况下和 Stop 一样先关 stdin；ctx 结束后不再等待，直接 SIGKILL 整个进程组。
func TestStopContext(t *testing.T) {
	p := startSh(t, "cat >/dev/null", []string{"PATH=/usr/bin:/bin"}, nil)
	p.StopContext(context.Background(), 3*time.Second, 3*time.Second)
	if st := p.ExitState(); st == nil || !st.Success() {
		t.Errorf("关闭 stdin 后 cat 应正常退出：%v", st)
	}

	p = startSh(t, `trap "" TERM; exec 0</dev/null; sleep 300 & wait`, []string{"PATH=/usr/bin:/bin"}, nil)
	waitGroupSize(t, p.PGID(), 2)
	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	start := time.Now()
	p.StopContext(ctx, 10*time.Second, 10*time.Second)
	if d := time.Since(start); d > 3*time.Second {
		t.Errorf("ctx 结束后应立即 SIGKILL，用了 %v", d)
	}
	if GroupAlive(p.PGID()) {
		t.Error("进程组仍然存在")
	}
}

// waitGroupSize 等到进程组里至少有 n 个进程（后台进程已经启动）。
func waitGroupSize(t *testing.T, pgid, n int) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if groupSize(pgid) >= n {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("进程组 %d 里的进程不足 %d 个", pgid, n)
}

func groupSize(pgid int) int {
	out, err := exec.Command("ps", "-A", "-o", "pgid=").Output()
	if err != nil {
		return 0
	}
	n := 0
	for _, f := range strings.Fields(string(out)) {
		if f == strconv.Itoa(pgid) {
			n++
		}
	}
	return n
}

func TestCleanupResidualKillsMatchingGroup(t *testing.T) {
	ctx := context.Background()
	p := startSh(t, "sleep 300 & wait", []string{"PATH=/usr/bin:/bin"}, nil)
	waitGroupSize(t, p.PGID(), 2)
	rec := p.Record()
	info, err := Inspect(ctx, rec.PID)
	if err != nil {
		t.Fatal(err)
	}
	if !rec.Matches(info) {
		t.Fatalf("记录应与 ps 一致：rec=%+v ps=%+v", rec, info)
	}
	res := CleanupResidual(ctx, []Record{rec}, 2*time.Second)
	if !res[0].Signaled {
		t.Fatalf("应清理匹配的残留进程：%+v", res[0])
	}
	<-p.Exited()
	if !groupGoneBy(p.PGID(), time.Now().Add(3*time.Second)) {
		t.Error("清理后进程组仍然存在")
	}
}

// TestCleanupResidualSparesReusedPID 模拟进程号被复用：同一个进程号，但启动时间或命令和记录不同，不能发信号。
func TestCleanupResidualSparesReusedPID(t *testing.T) {
	ctx := context.Background()
	victim := startSh(t, "sleep 300", []string{"PATH=/usr/bin:/bin"}, nil)
	real := victim.Record()
	cases := []Record{
		{PID: real.PID, PGID: real.PGID, StartedAt: real.StartedAt.Add(-time.Hour), Command: real.Command}, // 启动时间不符
		{PID: real.PID, PGID: real.PGID, StartedAt: real.StartedAt, Command: "node /old/agent.js"},         // 命令不符
		{PID: real.PID, PGID: real.PGID, StartedAt: real.StartedAt, Command: ""},                           // 没有命令
	}
	for _, res := range CleanupResidual(ctx, cases, time.Second) {
		if res.Signaled {
			t.Errorf("不符的记录不应发信号：%+v", res)
		}
	}
	time.Sleep(100 * time.Millisecond)
	if victim.ExitState() != nil || !GroupAlive(victim.PGID()) {
		t.Fatal("无关进程被误杀")
	}

	// 进程组已经不存在的记录：直接跳过。
	gone := startSh(t, "exit 0", []string{"PATH=/usr/bin:/bin"}, nil)
	gone.Wait()
	res := CleanupResidual(ctx, []Record{gone.Record()}, time.Second)
	if res[0].Signaled || !strings.Contains(res[0].Reason, "不存在") {
		t.Errorf("进程组不存在时应跳过：%+v", res[0])
	}
}

func TestRecordMatchesInterpreterPrefix(t *testing.T) {
	at := time.Date(2026, 12, 23, 6, 55, 12, 900_000_000, time.UTC)
	rec := Record{StartedAt: at, Command: "/repo/agents/typescript/node_modules/.bin/claude-agent-acp --x"}
	for info, want := range map[ProcessInfo]bool{
		{StartedAt: at.Truncate(time.Second), Command: rec.Command}:                                true,
		{StartedAt: at.Truncate(time.Second).Add(2 * time.Second), Command: "node " + rec.Command}: true,
		{StartedAt: at.Add(3 * time.Second), Command: rec.Command}:                                 false,
		{StartedAt: at, Command: "other " + rec.Command + " extra"}:                                false,
		{StartedAt: at, Command: "xclaude-agent-acp --x"}:                                          false,
	} {
		if rec.Matches(info) != want {
			t.Errorf("Matches(%+v) = %v", info, !want)
		}
	}
}

func TestParsePSLine(t *testing.T) {
	info, err := parsePSLine("Tue Dec  3 06:05:09 2026     /bin/sh -c sleep  300")
	if err != nil {
		t.Fatal(err)
	}
	if !info.StartedAt.Equal(time.Date(2026, 12, 3, 6, 5, 9, 0, time.UTC)) || info.Command != "/bin/sh -c sleep  300" {
		t.Errorf("parsePSLine = %+v", info)
	}
	if _, err := parsePSLine("garbage"); err == nil {
		t.Error("无法解析的输出应报错")
	}
	if _, err := Inspect(context.Background(), 0); err != ErrNoProcess {
		t.Errorf("Inspect(0) = %v", err)
	}
}

func TestStderrRedactsPEMBlocks(t *testing.T) {
	path := filepath.Join(t.TempDir(), "stderr.log")
	var lines []string
	p := startSh(t, `printf '%s\n' 'before' '-----BEGIN OPENSSH PRIVATE KEY-----' 'sensitive-body' 'second-part' '-----END OPENSSH PRIVATE KEY-----' 'after' '-----BEGIN PRIVATE KEY-----' 'incomplete-body' >&2`, nil, func(s *Spec) {
		s.StderrLog = path
		s.OnStderr = func(line string) { lines = append(lines, line) }
	})
	if _, err := p.Wait(); err != nil {
		t.Fatal(err)
	}
	<-p.stderrDone
	log, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	for _, text := range []string{string(log), strings.Join(lines, "\n"), strings.Join(p.StderrTail(0), "\n")} {
		if strings.Contains(text, "body") || strings.Contains(text, "second-part") ||
			!strings.Contains(text, "before") || !strings.Contains(text, "after") || strings.Count(text, "[REDACTED PRIVATE KEY]") != 2 {
			t.Fatalf("PEM 脱敏结果 = %q", text)
		}
	}
}

func TestRedact(t *testing.T) {
	cases := map[string]string{
		"key sk-ant-api03-abcdefghijklmnopqrstuvwxyz rest": "key [REDACTED] rest",
		"Authorization: Bearer abcdefghijklmnopqrstuvwx":   "Authorization: Bearer [REDACTED]",
		"OPENAI_API_KEY=abc123def456ghi":                   "OPENAI_API_KEY=[REDACTED]",
		`{"password": "hunter2hunter2"}`:                   `{"password": "[REDACTED]"}`,
		"aws AKIAABCDEFGHIJKLMNOP done":                    "aws [REDACTED] done",
		"gh ghp_abcdefghijklmnopqrstuvwxyz0123456789 end":  "gh [REDACTED] end",
		"-----BEGIN RSA PRIVATE KEY----- MIIE":             "[REDACTED PRIVATE KEY]",
		"普通的错误信息：connection refused (token budget 50)":     "普通的错误信息：connection refused (token budget 50)",
	}
	for in, want := range cases {
		if got := Redact(in); got != want {
			t.Errorf("Redact(%q) = %q，应为 %q", in, got, want)
		}
	}
}

func TestStartRejectsRelativePath(t *testing.T) {
	if _, err := Start(Spec{Path: "sh"}); err == nil {
		t.Error("相对路径应被拒绝")
	}
}

// WithUmask 修改 umask 期间不会启动子进程：子进程不会继承临时的 umask。
func TestWithUmaskBlocksStart(t *testing.T) {
	old := syscall.Umask(0o022)
	syscall.Umask(old)
	dir := t.TempDir() // 在改 umask 之前建好
	entered := make(chan struct{})
	release := make(chan struct{})
	go WithUmask(0o177, func() {
		close(entered)
		<-release
	})
	<-entered
	type started struct {
		p   *Process
		err error
	}
	done := make(chan started, 1)
	go func() {
		p, err := Start(Spec{Path: "/bin/sh", Args: []string{"-c", "umask"}, Dir: dir})
		done <- started{p, err}
	}()
	select {
	case <-done:
		close(release)
		t.Fatal("WithUmask 期间启动了子进程")
	case <-time.After(200 * time.Millisecond):
	}
	close(release)
	r := <-done
	if r.err != nil {
		t.Fatal(r.err)
	}
	out, _ := io.ReadAll(r.p.Stdout)
	<-r.p.Exited()
	got, err := strconv.ParseInt(strings.TrimSpace(string(out)), 8, 32)
	if err != nil || int(got) != old {
		t.Errorf("子进程的 umask = %q，期望 %#o", out, old)
	}
}
