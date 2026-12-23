// Command sn-workbench 是 sn-workbench 唯一的可执行文件。
//
// 用法：sn-workbench [--data-dir <目录>] [--config <文件>] <子命令> [参数]
// 全局参数只能写在子命令前面。
package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"runtime/debug"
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
  serve      在前台运行服务
  start      在后台启动服务
  stop       停止后台服务
  restart    重启后台服务
  status     查看服务状态
  logs       查看服务日志
  open       登录并打开网页
  doctor     检查运行环境
  openapi    输出 OpenAPI 文档
  version    输出版本
  tui        打开终端界面
  run        在命令行执行一个任务
  acp        作为编辑器的 ACP agent 运行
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
	_ = rest
	switch cmd {
	case "version":
		fmt.Fprintln(stdout, versionString())
		return 0
	case "serve", "start", "stop", "restart", "status", "logs", "open", "doctor", "openapi", "tui", "run", "acp":
		fmt.Fprintf(stderr, "sn-workbench: 子命令 %s 尚未实现\n", cmd)
		return 2
	default:
		fmt.Fprintf(stderr, "sn-workbench: 未知子命令 %q\n\n%s", cmd, usage)
		return 2
	}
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
