//go:build unix

// Package launch 启动交互层（tui、run、acp，执行计划 §11 和 D14）：确认服务在运行后，
// 用 syscall.Exec 让 node 接管当前进程。
//
// 整个过程不往 stdout 写任何内容：编辑器桥的 stdout 是 ACP 消息流，多写一个字节都会破坏它。
// 提示和错误一律写到 stderr。
package launch

import (
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"

	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/daemon"
)

// 退出码。
const (
	exitError = 1
	// ExitNotReady 表示交互层没有构建，或找不到 node。
	ExitNotReady = 2
)

// Env 是启动交互层所需的环境。
type Env struct {
	// DataDir 是数据目录的绝对路径。
	DataDir string
	// ConfigFlag 是 --config 参数的原值。
	ConfigFlag string
	// Executable 是 sn-workbench 可执行文件的路径；服务不在运行时用它执行 start。
	Executable string
	// Stderr 接收提示和错误。launch 没有 stdout。
	Stderr io.Writer
	// Getenv 为 nil 时用 os.Getenv。
	Getenv func(string) string
	// HomeDir 为空时用 os.UserHomeDir。
	HomeDir string
	// Environ 为 nil 时用 os.Environ。
	Environ func() []string
	// LookPath 为 nil 时用 exec.LookPath。
	LookPath func(string) (string, error)
	// Exec 为 nil 时用 syscall.Exec；成功时不返回。
	Exec func(argv0 string, argv []string, envv []string) error
}

// Target 返回子命令对应的 main.js（相对 root_dir）和传给它的参数前缀。
func Target(sub string) (rel string, prefix []string, ok bool) {
	switch sub {
	case "tui", "run":
		return filepath.Join("clients", "terminal", "dist", "main.js"), []string{sub}, true
	case "acp":
		return filepath.Join("clients", "editor", "dist", "main.js"), nil, true
	}
	return "", nil, false
}

// Run 启动交互层。args 是子命令之后的参数，原样传给 main.js。只在出错时返回。
func Run(env Env, sub string, args []string) int {
	stderr := env.Stderr
	if stderr == nil {
		stderr = os.Stderr
	}
	rel, prefix, ok := Target(sub)
	if !ok {
		fmt.Fprintf(stderr, "sn-workbench: 未知的交互层子命令 %q\n", sub)
		return ExitNotReady
	}
	home := env.HomeDir
	if home == "" {
		home, _ = os.UserHomeDir()
	}
	cfg, err := config.Load(config.LoadOptions{
		DataDir: env.DataDir, ConfigFlag: env.ConfigFlag, Getenv: env.Getenv, HomeDir: home, Executable: env.Executable,
	})
	if err != nil {
		fmt.Fprintf(stderr, "sn-workbench: 配置无效：%v\n", err)
		return exitError
	}

	// 1. 目标 main.js 必须存在。
	mainJS := filepath.Join(cfg.RootDir, rel)
	if fi, err := os.Stat(mainJS); err != nil || fi.IsDir() {
		fmt.Fprintf(stderr, "未构建：先运行 make build（缺少 %s）\n", mainJS)
		return ExitNotReady
	}

	// 2. 必须有 node。
	lookPath := env.LookPath
	if lookPath == nil {
		lookPath = exec.LookPath
	}
	node, err := lookPath("node")
	if err != nil {
		fmt.Fprintln(stderr, "sn-workbench: 找不到 node：tui、run、acp 需要 Node.js（建议 22.19 或更高），安装后确认 node 在 PATH 里")
		return ExitNotReady
	}

	// 3. 确认服务在运行；不在运行就执行 start（输出写到 stderr）。
	denv := daemon.Env{DataDir: env.DataDir, ConfigFlag: env.ConfigFlag, Executable: env.Executable, Stdout: stderr, Stderr: stderr,
		Getenv: env.Getenv, HomeDir: home}
	if st := daemon.Probe(denv); !st.Running {
		if code := startServer(env, stderr); code != 0 {
			fmt.Fprintln(stderr, "sn-workbench: 服务启动失败，交互层没有启动")
			return exitError
		}
	}

	// 4. 在当前环境变量的基础上设置 SN_WORKBENCH_HOME。
	environ := env.Environ
	if environ == nil {
		environ = os.Environ
	}
	envv := setEnv(environ(), config.EnvHome, env.DataDir)

	// 5. 让 node 接管当前进程。
	argv := append(append([]string{"node", mainJS}, prefix...), args...)
	execFn := env.Exec
	if execFn == nil {
		execFn = syscall.Exec
	}
	err = execFn(node, argv, envv)
	fmt.Fprintf(stderr, "sn-workbench: 启动 node 失败：%v\n", err)
	return exitError
}

// startServer 用子进程执行 `sn-workbench start`：服务成为独立会话里的进程，不会挂在 node 下面。
func startServer(env Env, stderr io.Writer) int {
	exe := env.Executable
	if exe == "" {
		var err error
		if exe, err = os.Executable(); err != nil {
			fmt.Fprintf(stderr, "sn-workbench: 找不到可执行文件：%v\n", err)
			return exitError
		}
	}
	args := []string{"--data-dir", env.DataDir}
	if env.ConfigFlag != "" {
		args = append(args, "--config", env.ConfigFlag)
	}
	cmd := exec.Command(exe, append(args, "start")...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = nil, stderr, stderr
	if err := cmd.Run(); err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			return exitErr.ExitCode()
		}
		fmt.Fprintf(stderr, "sn-workbench: 执行 start 失败：%v\n", err)
		return exitError
	}
	return 0
}

// setEnv 返回设置了 name=value 的环境变量列表（替换已有的同名变量）。
func setEnv(env []string, name, value string) []string {
	out := make([]string, 0, len(env)+1)
	for _, kv := range env {
		if k, _, _ := strings.Cut(kv, "="); k == name {
			continue
		}
		out = append(out, kv)
	}
	return append(out, name+"="+value)
}
