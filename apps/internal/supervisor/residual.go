//go:build unix

package supervisor

import (
	"context"
	"errors"
	"fmt"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// Record 是写入 processes 表的进程信息，重启后据此判断残留进程能不能清理。
type Record struct {
	PID       int
	PGID      int
	StartedAt time.Time
	// Command 是启动时的命令行，参数用空格连接。
	Command string
}

// StartTimeTolerance 是比对进程启动时间时允许的误差。
const StartTimeTolerance = 2 * time.Second

// ProcessInfo 是 ps 查到的进程信息。
type ProcessInfo struct {
	StartedAt time.Time
	Command   string
}

// ErrNoProcess 表示 ps 查不到这个进程。
var ErrNoProcess = errors.New("进程不存在")

// Inspect 用 `ps -ww -o lstart=,command= -p <pid>` 查询进程的启动时间和命令行。
// 以 LC_ALL=C、TZ=UTC 运行 ps，输出格式稳定，时间按 UTC 解析。
func Inspect(ctx context.Context, pid int) (ProcessInfo, error) {
	if pid <= 0 {
		return ProcessInfo{}, ErrNoProcess
	}
	cmd := exec.CommandContext(ctx, "ps", "-ww", "-o", "lstart=,command=", "-p", strconv.Itoa(pid))
	cmd.Env = []string{"LC_ALL=C", "LANG=C", "TZ=UTC", "PATH=/bin:/usr/bin"}
	out, err := cmd.Output()
	line := strings.TrimSpace(string(out))
	if line == "" {
		// ps 对不存在的进程以非 0 退出且没有输出。
		if err != nil {
			var exitErr *exec.ExitError
			if !errors.As(err, &exitErr) {
				return ProcessInfo{}, fmt.Errorf("运行 ps 失败：%w", err)
			}
		}
		return ProcessInfo{}, ErrNoProcess
	}
	return parsePSLine(strings.SplitN(line, "\n", 2)[0])
}

// parsePSLine 解析「Tue Dec 23 06:55:12 2026 /bin/sh -c ...」：前 5 个字段是启动时间，其余原样是命令行。
func parsePSLine(line string) (ProcessInfo, error) {
	rest := line
	var fields []string
	for range 5 {
		rest = strings.TrimLeft(rest, " \t")
		end := strings.IndexAny(rest, " \t")
		if end < 0 {
			return ProcessInfo{}, fmt.Errorf("无法解析 ps 输出：%q", line)
		}
		fields = append(fields, rest[:end])
		rest = rest[end:]
	}
	started, err := time.ParseInLocation("Mon Jan 2 15:04:05 2006", strings.Join(fields, " "), time.UTC)
	if err != nil {
		return ProcessInfo{}, fmt.Errorf("无法解析 ps 的启动时间 %q：%w", strings.Join(fields, " "), err)
	}
	return ProcessInfo{StartedAt: started, Command: strings.TrimLeft(rest, " \t")}, nil
}

// Matches 判断 ps 查到的进程是不是记录里的那个：启动时间相差不超过 2 秒，并且命令行一致。
//
// 命令行允许多出解释器前缀：用 #!/usr/bin/env node 之类启动的脚本，ps 显示为「node <脚本> 参数」，
// 记录里是「<脚本> 参数」。
func (r Record) Matches(info ProcessInfo) bool {
	d := info.StartedAt.Sub(r.StartedAt.Truncate(time.Second))
	if d < 0 {
		d = -d
	}
	if d > StartTimeTolerance {
		return false
	}
	if r.Command == "" {
		return false
	}
	return info.Command == r.Command || strings.HasSuffix(info.Command, " "+r.Command)
}

// CleanupResult 说明对一条残留记录做了什么。
type CleanupResult struct {
	Record Record
	// Signaled 为 true 表示发过信号。
	Signaled bool
	// Killed 为 true 表示 SIGTERM 之后还在，发了 SIGKILL。
	Killed bool
	// Reason 说明没有发信号的原因（进程组已不存在、启动时间或命令不符等）。
	Reason string
}

// CleanupResidual 清理服务重启前留下的执行器进程。对每条记录，只有同时满足两个条件才发信号：
//   - 进程组仍然存活（kill(-pgid, 0) 成功）；
//   - ps 查到的启动时间和命令与记录一致（启动时间允许相差 2 秒）。
//
// 满足条件的进程组先收到 SIGTERM，grace 之后还在的收到 SIGKILL。函数返回时所有判断和信号都已完成。
func CleanupResidual(ctx context.Context, records []Record, grace time.Duration) []CleanupResult {
	results := make([]CleanupResult, len(records))
	var targets []int
	for i, rec := range records {
		results[i].Record = rec
		switch {
		case rec.PGID <= 1 || rec.PID <= 1:
			results[i].Reason = "记录无效"
			continue
		case !GroupAlive(rec.PGID):
			results[i].Reason = "进程组已不存在"
			continue
		}
		info, err := Inspect(ctx, rec.PID)
		if err != nil {
			results[i].Reason = "查不到进程：" + err.Error()
			continue
		}
		if !rec.Matches(info) {
			results[i].Reason = "启动时间或命令与记录不符，可能是复用了进程号的其他程序"
			continue
		}
		if err := syscall.Kill(-rec.PGID, syscall.SIGTERM); err != nil && !errors.Is(err, syscall.ESRCH) {
			results[i].Reason = "发送 SIGTERM 失败：" + err.Error()
			continue
		}
		results[i].Signaled = true
		targets = append(targets, i)
	}
	deadline := time.Now().Add(grace)
	for _, i := range targets {
		pgid := results[i].Record.PGID
		if !groupGoneBy(pgid, deadline) {
			syscall.Kill(-pgid, syscall.SIGKILL)
			results[i].Killed = true
		}
	}
	return results
}
