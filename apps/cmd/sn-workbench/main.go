// Command sn-workbench 是 sn-workbench 唯一的可执行文件。
//
// 用法：sn-workbench [--data-dir <目录>] [--config <文件>] <子命令> [参数]
// 全局参数只能写在子命令前面。
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/signal"
	"runtime/debug"
	"syscall"

	"sn-workbench/apps/internal/app"
	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/daemon"
	"sn-workbench/apps/internal/httpapi"
	"sn-workbench/apps/internal/launch"
)

// version 由构建时的 -ldflags "-X main.version=…" 设置。
var version = "dev"

// globalOptions 是写在子命令前面的全局参数。
type globalOptions struct {
	dataDir    string
	configPath string
}

const usage = `用法：sn-workbench [--data-dir <目录>] [--config <文件>] <子命令> [参数]

子命令：
  serve [--no-tcp]          在前台运行服务
  start                     在后台启动服务
  stop                      停止后台服务
  restart                   重启后台服务
  status [--json]           查看服务状态（在运行时退出码为 0，不在运行时为 3）
  logs [--lines N] [-f]     查看服务日志
  open [--print-url]        登录并打开网页
  doctor [--json]           检查运行环境
  openapi                   输出 OpenAPI 文档（YAML）
  version                   输出版本
  tui [参数]                打开终端界面
  run [参数]                在命令行执行一个任务
  acp [参数]                作为编辑器的 ACP agent 运行

数据目录：--data-dir，其次环境变量 SN_WORKBENCH_HOME，默认 ~/.sn/workbench。
配置文件：--config，其次环境变量 SN_WORKBENCH_CONFIG，其次数据目录里的 config.yaml。
`

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(args []string, stdout, stderr io.Writer) int {
	fs := flag.NewFlagSet("sn-workbench", flag.ContinueOnError)
	fs.SetOutput(stderr)
	fs.Usage = func() { fmt.Fprint(stderr, usage) }
	var opts globalOptions
	fs.StringVar(&opts.dataDir, "data-dir", "", "数据目录")
	fs.StringVar(&opts.configPath, "config", "", "配置文件")
	if err := fs.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return 0
		}
		return 2
	}
	if fs.NArg() == 0 {
		fmt.Fprint(stderr, usage)
		return 2
	}
	cmd, rest := fs.Arg(0), fs.Args()[1:]

	// 不需要数据目录的子命令。
	switch cmd {
	case "version":
		if len(rest) > 0 {
			return usageError(stderr, cmd, "不接受参数")
		}
		fmt.Fprintln(stdout, versionString())
		return 0
	case "openapi":
		if len(rest) > 0 {
			return usageError(stderr, cmd, "不接受参数")
		}
		spec, err := httpapi.SpecYAML()
		if err != nil {
			fmt.Fprintf(stderr, "sn-workbench: 生成 OpenAPI 文档失败：%v\n", err)
			return 1
		}
		stdout.Write(spec)
		return 0
	case "serve", "start", "stop", "restart", "status", "logs", "open", "doctor", "tui", "run", "acp":
	default:
		fmt.Fprintf(stderr, "sn-workbench: 未知子命令 %q\n\n%s", cmd, usage)
		return 2
	}

	home, _ := os.UserHomeDir()
	dataDir, err := config.ResolveDataDir(opts.dataDir, os.Getenv, home)
	if err != nil {
		fmt.Fprintf(stderr, "sn-workbench: %v\n", err)
		return 2
	}
	exe, err := os.Executable()
	if err != nil {
		fmt.Fprintf(stderr, "sn-workbench: 找不到可执行文件：%v\n", err)
		return 1
	}

	// 交互层：参数原样交给 main.js，不在这里解析。
	if _, _, ok := launch.Target(cmd); ok {
		return launch.Run(launch.Env{DataDir: dataDir, ConfigFlag: opts.configPath, Executable: exe, Stderr: stderr, HomeDir: home}, cmd, rest)
	}

	env := daemon.Env{DataDir: dataDir, ConfigFlag: opts.configPath, Executable: exe, Stdout: stdout, Stderr: stderr, HomeDir: home, Version: version}
	sub := flag.NewFlagSet("sn-workbench "+cmd, flag.ContinueOnError)
	sub.SetOutput(stderr)
	switch cmd {
	case "serve":
		noTCP := sub.Bool("no-tcp", false, "不开 TCP 监听，只用 Unix socket")
		if code, ok := parseSub(sub, rest); !ok {
			return code
		}
		return serve(dataDir, opts.configPath, home, exe, *noTCP, stderr)
	case "start", "stop", "restart":
		if code, ok := parseSub(sub, rest); !ok {
			return code
		}
		switch cmd {
		case "start":
			return daemon.Start(env)
		case "stop":
			return daemon.Stop(env)
		}
		return daemon.Restart(env)
	case "status":
		asJSON := sub.Bool("json", false, "输出 JSON")
		if code, ok := parseSub(sub, rest); !ok {
			return code
		}
		return daemon.Status(env, *asJSON)
	case "logs":
		lines := sub.Int("lines", 50, "显示最后 N 行")
		follow := sub.Bool("f", false, "持续跟踪")
		if code, ok := parseSub(sub, rest); !ok {
			return code
		}
		ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
		defer stop()
		return daemon.Logs(ctx, env, *lines, *follow)
	case "open":
		printURL := sub.Bool("print-url", false, "只打印登录网址，不打开浏览器")
		if code, ok := parseSub(sub, rest); !ok {
			return code
		}
		return daemon.Open(env, *printURL)
	case "doctor":
		asJSON := sub.Bool("json", false, "输出 JSON")
		if code, ok := parseSub(sub, rest); !ok {
			return code
		}
		return daemon.Doctor(env, *asJSON)
	}
	return 2
}

// parseSub 解析子命令的参数；不接受多余的位置参数。
func parseSub(fs *flag.FlagSet, args []string) (int, bool) {
	if err := fs.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return 0, false
		}
		return 2, false
	}
	if fs.NArg() > 0 {
		fmt.Fprintf(fs.Output(), "%s：多余的参数 %q\n", fs.Name(), fs.Args())
		return 2, false
	}
	return 0, true
}

func usageError(stderr io.Writer, cmd, msg string) int {
	fmt.Fprintf(stderr, "sn-workbench %s：%s\n", cmd, msg)
	return 2
}

// serve 在前台运行服务，日志写到 stderr（start 拉起时为 logs/server.log）。
func serve(dataDir, configFlag, home, exe string, noTCP bool, stderr io.Writer) int {
	logger := app.NewLogger(stderr, slog.LevelInfo)
	err := app.Run(context.Background(), app.Options{
		DataDir:    dataDir,
		ConfigFlag: configFlag,
		HomeDir:    home,
		Executable: exe,
		NoTCP:      noTCP,
		Version:    version,
		Logger:     logger,
		Setup:      app.WireSessions,
	})
	if err != nil {
		fmt.Fprintf(stderr, "sn-workbench: %v\n", err)
		return 1
	}
	return 0
}

// versionString 返回 "sn-workbench <version> (<vcs.revision>, <go version>)"。
func versionString() string {
	revision, goVersion := "unknown", "unknown"
	if info, ok := debug.ReadBuildInfo(); ok {
		goVersion = info.GoVersion
		for _, s := range info.Settings {
			if s.Key == "vcs.revision" && s.Value != "" {
				revision = s.Value
				if len(revision) > 12 {
					revision = revision[:12]
				}
			}
		}
	}
	return fmt.Sprintf("sn-workbench %s (%s, %s)", version, revision, goVersion)
}
