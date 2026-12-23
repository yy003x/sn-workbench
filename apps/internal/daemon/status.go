//go:build unix

package daemon

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"time"

	"sn-workbench/apps/internal/store"
)

// StatusInfo 是 status --json 的输出。
type StatusInfo struct {
	Running      bool   `json:"running"`
	PID          int    `json:"pid,omitempty"`
	UptimeS      int64  `json:"uptime_s,omitempty"`
	Version      string `json:"version,omitempty"`
	Unix         string `json:"unix,omitempty"`
	TCP          string `json:"tcp,omitempty"`
	RunningTurns *int   `json:"running_turns,omitempty"`
	DataDir      string `json:"data_dir"`
}

// Status 显示服务状态：在运行时退出码为 0，不在运行时为 3。
func Status(env Env, asJSON bool) int {
	st := Probe(env)
	info := StatusInfo{Running: st.Running, DataDir: env.DataDir}
	if st.Running {
		info.PID, info.UptimeS, info.Version = st.PID(), st.Health.UptimeS, st.Health.Version
		info.Unix, info.TCP = st.Socket, endpointTCP(st.Endpoint)
		if n, err := countRunningTurns(env); err == nil {
			info.RunningTurns = &n
		}
	}
	if asJSON {
		enc := json.NewEncoder(env.Stdout)
		enc.SetIndent("", "  ")
		enc.Encode(info)
	} else if !st.Running {
		fmt.Fprintln(env.Stdout, "未运行")
		fmt.Fprintf(env.Stdout, "  数据目录：%s\n", env.DataDir)
	} else {
		fmt.Fprintln(env.Stdout, "运行中")
		fmt.Fprintf(env.Stdout, "  进程号：%d\n", info.PID)
		fmt.Fprintf(env.Stdout, "  运行时长：%s\n", time.Duration(info.UptimeS)*time.Second)
		fmt.Fprintf(env.Stdout, "  版本：%s\n", info.Version)
		fmt.Fprintf(env.Stdout, "  Unix socket：%s\n", info.Unix)
		if info.TCP != "" {
			fmt.Fprintf(env.Stdout, "  TCP：http://%s\n", info.TCP)
		} else {
			fmt.Fprintln(env.Stdout, "  TCP：未开启")
		}
		if info.RunningTurns != nil {
			fmt.Fprintf(env.Stdout, "  运行中的轮次：%d\n", *info.RunningTurns)
		}
		fmt.Fprintf(env.Stdout, "  数据目录：%s\n", env.DataDir)
	}
	if !st.Running {
		return ExitNotRunning
	}
	return ExitOK
}

// countRunningTurns 以只读方式打开数据库，统计运行中（含等待审批）的轮次。
func countRunningTurns(env Env) (int, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	db, err := store.OpenReadOnly(ctx, env.paths().DB)
	if err != nil {
		return 0, err
	}
	defer db.Close()
	return db.CountTurnsByStatus(ctx, "running", "awaiting_approval")
}

// Logs 显示 logs/server.log 的最后 lines 行；follow 为 true 时持续跟踪，直到 ctx 结束。
func Logs(ctx context.Context, env Env, lines int, follow bool) int {
	path := env.paths().ServerLog
	if lines < 0 {
		lines = 0
	}
	tail, err := TailLines(path, lines)
	if err != nil && !(follow && errors.Is(err, os.ErrNotExist)) {
		if errors.Is(err, os.ErrNotExist) {
			fmt.Fprintf(env.Stderr, "sn-workbench: 还没有日志：%s\n", path)
		} else {
			fmt.Fprintf(env.Stderr, "sn-workbench: %v\n", err)
		}
		return ExitError
	}
	for _, l := range tail {
		fmt.Fprintln(env.Stdout, l)
	}
	if !follow {
		return ExitOK
	}
	if err := followFile(ctx, path, env.Stdout); err != nil && !errors.Is(err, context.Canceled) {
		fmt.Fprintf(env.Stderr, "sn-workbench: %v\n", err)
		return ExitError
	}
	return ExitOK
}

// TailLines 返回文件最后 n 行（不含换行符）。
func TailLines(path string, n int) ([]string, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	fi, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if n <= 0 {
		return nil, nil
	}
	size := fi.Size()
	const chunk = 64 << 10
	var buf []byte
	for off := size; off > 0; {
		step := min(int64(chunk), off)
		off -= step
		part := make([]byte, step)
		if _, err := f.ReadAt(part, off); err != nil && !errors.Is(err, io.EOF) {
			return nil, err
		}
		buf = append(part, buf...)
		// 末尾的换行不算一行的开始，所以需要 n+1 个换行才能确定 n 行。
		if bytes.Count(buf, []byte("\n")) > n {
			break
		}
	}
	buf = bytes.TrimSuffix(buf, []byte("\n"))
	if len(buf) == 0 {
		return nil, nil
	}
	all := bytes.Split(buf, []byte("\n"))
	if len(all) > n {
		all = all[len(all)-n:]
	}
	out := make([]string, len(all))
	for i, l := range all {
		out[i] = string(l)
	}
	return out, nil
}

// followFile 从文件末尾开始持续输出新内容；文件被轮转或截断时从头读新文件。
func followFile(ctx context.Context, path string, w io.Writer) error {
	var (
		f   *os.File
		pos int64
	)
	defer func() {
		if f != nil {
			f.Close()
		}
	}()
	open := func(fromEnd bool) error {
		nf, err := os.Open(path)
		if err != nil {
			return err
		}
		if f != nil {
			f.Close()
		}
		f, pos = nf, 0
		if fromEnd {
			if pos, err = f.Seek(0, io.SeekEnd); err != nil {
				return err
			}
		}
		return nil
	}
	if err := open(true); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	buf := make([]byte, 32<<10)
	for {
		if f == nil {
			if err := open(false); err != nil && !errors.Is(err, os.ErrNotExist) {
				return err
			}
		}
		if f != nil {
			for {
				n, err := f.ReadAt(buf, pos)
				if n > 0 {
					w.Write(buf[:n])
					pos += int64(n)
				}
				if err != nil || n == 0 {
					break
				}
			}
			// 轮转（换了文件）或截断（变短）时重新打开。
			if cur, err := os.Stat(path); err == nil {
				old, _ := f.Stat()
				if !os.SameFile(cur, old) || cur.Size() < pos {
					if err := open(false); err != nil && !errors.Is(err, os.ErrNotExist) {
						return err
					}
					continue
				}
			}
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(200 * time.Millisecond):
		}
	}
}
