//go:build unix

package daemon

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"sn-workbench/apps/internal/agents"
	"sn-workbench/apps/internal/config"
	"sn-workbench/apps/internal/webui"
)

// 检查结果的状态。
const (
	CheckOK   = "ok"
	CheckWarn = "warn"
	CheckFail = "fail"
)

// Check 是 doctor 的一项检查。只有 fail 表示服务本身无法运行。
type Check struct {
	Name   string `json:"name"`
	Status string `json:"status"`
	Detail string `json:"detail"`
}

// DoctorReport 是 doctor --json 的输出。
type DoctorReport struct {
	OK     bool    `json:"ok"`
	Checks []Check `json:"checks"`
}

// MinNodeVersion 是交互层建议的最低 Node 版本。只用来提示，不阻止运行。
var MinNodeVersion = [3]int{22, 19, 0}

// Doctor 检查运行环境（执行计划 §11 的 doctor）。只有服务本身无法运行时才以 1 退出。
func Doctor(env Env, asJSON bool) int {
	report := RunChecks(env)
	if asJSON {
		enc := json.NewEncoder(env.Stdout)
		enc.SetIndent("", "  ")
		enc.Encode(report)
	} else {
		for _, c := range report.Checks {
			fmt.Fprintf(env.Stdout, "[%s] %s：%s\n", c.Status, c.Name, c.Detail)
		}
		if report.OK {
			fmt.Fprintln(env.Stdout, "服务可以运行。")
		} else {
			fmt.Fprintln(env.Stdout, "有影响服务运行的问题（fail），请先处理。")
		}
	}
	if !report.OK {
		return ExitError
	}
	return ExitOK
}

// RunChecks 执行全部检查。
func RunChecks(env Env) DoctorReport {
	var checks []Check
	add := func(name, status, format string, args ...any) {
		checks = append(checks, Check{Name: name, Status: status, Detail: fmt.Sprintf(format, args...)})
	}

	// 数据目录。
	exists, perm, err := config.CheckDataDir(env.DataDir)
	switch {
	case err != nil:
		add("数据目录", CheckFail, "%s：%v", env.DataDir, err)
	case !exists:
		add("数据目录", CheckOK, "%s 不存在，首次启动时以 0700 创建", env.DataDir)
	case perm&0o077 != 0:
		add("数据目录", CheckWarn, "%s 的权限为 %#o，启动时会收紧为 0700", env.DataDir, perm)
	default:
		add("数据目录", CheckOK, "%s（%#o）", env.DataDir, perm)
	}

	// 配置。
	cfg, cfgErr := env.LoadConfig()
	if cfgErr != nil {
		add("配置", CheckFail, "%v", cfgErr)
	} else if cfg.Source != "" {
		add("配置", CheckOK, "有效（%s）", cfg.Source)
	} else {
		add("配置", CheckOK, "有效（内置默认值）")
	}

	// socket 路径。
	socket := env.paths().DefaultSocket
	if cfg != nil {
		socket = cfg.SocketPath
	}
	if n := len(socket); n > config.MaxSocketPathBytes {
		add("socket 路径", CheckFail, "%s 有 %d 字节，超过 %d 字节，请在配置里把 listen.unix 改短", socket, n, config.MaxSocketPathBytes)
	} else {
		add("socket 路径", CheckOK, "%s（%d 字节）", socket, n)
	}

	st := Probe(env)
	if cfg != nil {
		checks = append(checks, checkTCP(cfg.Listen.TCP, st))
	}
	if st.Running {
		add("服务", CheckOK, "运行中（进程号 %d，版本 %s）", st.PID(), st.Health.Version)
	} else {
		add("服务", CheckOK, "未运行")
	}

	if cfg != nil {
		checks = append(checks, checkInstall(cfg.RootDir)...)
	}
	checks = append(checks, checkNode(), checkTool("uv", "Python 执行器的环境由 uv 管理"))
	if cfg != nil {
		checks = append(checks, checkAgents(cfg)...)
	}

	ok := true
	for _, c := range checks {
		if c.Status == CheckFail {
			ok = false
		}
	}
	return DoctorReport{OK: ok, Checks: checks}
}

func checkTCP(addr string, st State) Check {
	c := Check{Name: "TCP 端口", Status: CheckOK}
	if addr == "" {
		c.Detail = "未开启 TCP（listen.tcp 为空）"
		return c
	}
	if st.Running && st.Endpoint != nil && st.Endpoint.TCP != "" && sameAddr(addr, st.Endpoint.TCP) {
		c.Detail = fmt.Sprintf("%s 由运行中的服务使用", st.Endpoint.TCP)
		return c
	}
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		c.Status, c.Detail = CheckFail, fmt.Sprintf("%s 无法监听（%v）；可在配置里改 listen.tcp，或 serve --no-tcp", addr, err)
		return c
	}
	ln.Close()
	c.Detail = addr + " 可用"
	return c
}

// sameAddr 判断配置的地址和实际监听的地址是否一致（配置的端口为 0 时只比较主机）。
func sameAddr(configured, actual string) bool {
	ch, cp, err1 := net.SplitHostPort(configured)
	ah, ap, err2 := net.SplitHostPort(actual)
	if err1 != nil || err2 != nil {
		return false
	}
	if ch == "localhost" {
		ch = "127.0.0.1"
	}
	return ch == ah && (cp == ap || cp == "0")
}

func checkInstall(root string) []Check {
	var checks []Check
	fi, err := os.Stat(root)
	if err != nil || !fi.IsDir() {
		return []Check{{Name: "root_dir", Status: CheckWarn, Detail: fmt.Sprintf("%s 不存在；交互层和执行器都从这里查找，请在配置里设置 root_dir", root)}}
	}
	checks = append(checks, Check{Name: "root_dir", Status: CheckOK, Detail: root})
	exists := func(rel string) bool {
		_, err := os.Stat(filepath.Join(root, rel))
		return err == nil
	}
	for _, f := range []struct{ name, rel, missing string }{
		{"终端界面", "clients/terminal/dist/main.js", "未构建，tui 和 run 不可用：先运行 make build"},
		{"编辑器桥", "clients/editor/dist/main.js", "未构建，acp 不可用：先运行 make build"},
		{"TypeScript 执行器", "agents/typescript/node_modules/.bin", "未安装：先运行 make setup"},
		{"Python 执行器", "agents/python/.venv", "未安装：先运行 make setup"},
	} {
		if exists(f.rel) {
			checks = append(checks, Check{Name: f.name, Status: CheckOK, Detail: filepath.Join(root, f.rel)})
		} else {
			checks = append(checks, Check{Name: f.name, Status: CheckWarn, Detail: filepath.Join(root, f.rel) + " " + f.missing})
		}
	}
	switch {
	case webui.Embedded():
		checks = append(checks, Check{Name: "网页", Status: CheckOK, Detail: "已嵌入可执行文件"})
	case exists("clients/web/dist/index.html"):
		checks = append(checks, Check{Name: "网页", Status: CheckWarn, Detail: "已构建但没有嵌入当前的可执行文件：运行 make build"})
	default:
		checks = append(checks, Check{Name: "网页", Status: CheckWarn, Detail: "未构建：先运行 make build"})
	}
	return checks
}

var nodeVersionPattern = regexp.MustCompile(`^v?(\d+)\.(\d+)\.(\d+)`)

func checkNode() Check {
	c := Check{Name: "node", Status: CheckOK}
	path, err := exec.LookPath("node")
	if err != nil {
		c.Status, c.Detail = CheckWarn, "找不到 node；tui、run、acp 和 TypeScript 执行器不可用"
		return c
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, path, "--version").Output()
	if err != nil {
		c.Status, c.Detail = CheckWarn, fmt.Sprintf("%s 无法运行：%v", path, err)
		return c
	}
	ver := strings.TrimSpace(string(out))
	m := nodeVersionPattern.FindStringSubmatch(ver)
	if m == nil {
		c.Status, c.Detail = CheckWarn, fmt.Sprintf("%s（%s），无法识别版本", path, ver)
		return c
	}
	var got [3]int
	for i := range got {
		got[i], _ = strconv.Atoi(m[i+1])
	}
	c.Detail = fmt.Sprintf("%s（%s）", path, ver)
	if versionLess(got, MinNodeVersion) {
		c.Status = CheckWarn
		c.Detail += fmt.Sprintf("，低于建议的 %d.%d", MinNodeVersion[0], MinNodeVersion[1])
	}
	return c
}

func versionLess(a, b [3]int) bool {
	for i := range a {
		if a[i] != b[i] {
			return a[i] < b[i]
		}
	}
	return false
}

func checkTool(name, purpose string) Check {
	if path, err := exec.LookPath(name); err == nil {
		return Check{Name: name, Status: CheckOK, Detail: path}
	}
	return Check{Name: name, Status: CheckWarn, Detail: "找不到 " + name + "；" + purpose}
}

func checkAgents(cfg *config.Config) []Check {
	reg, err := agents.Load(cfg)
	if err != nil {
		return []Check{{Name: "执行器注册表", Status: CheckWarn, Detail: err.Error()}}
	}
	var checks []Check
	for _, spec := range reg.Agents {
		c := Check{Name: "执行器 " + spec.ID, Status: CheckOK}
		path, err := agents.ResolveCommand(cfg.RootDir, spec.Command, exec.LookPath)
		var problems []string
		if err != nil {
			if errors.Is(err, agents.ErrCommandNotFound) {
				problems = append(problems, "找不到命令 "+spec.Command)
			} else {
				problems = append(problems, err.Error())
			}
		}
		if missing := agents.MissingRequires(spec, exec.LookPath); len(missing) > 0 {
			problems = append(problems, "缺少 "+strings.Join(missing, "、"))
		}
		if len(problems) > 0 {
			c.Status = CheckWarn
			c.Detail = strings.Join(problems, "；")
			if spec.InstallHint != "" {
				c.Detail += "（" + spec.InstallHint + "）"
			}
		} else {
			c.Detail = path
		}
		checks = append(checks, c)
	}
	return checks
}
