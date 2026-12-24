//go:build unix

// Package supervisor 管理执行器子进程：独立进程组、环境变量白名单、stderr 日志、
// 进程组信号与终止顺序，以及重启后对残留进程的安全清理。
//
// ACP 相关的动作（session/cancel、session/close）由调用方完成；本包只提供进程层面的原语：
// Start、CloseStdin、Signal、Terminate、Stop。
package supervisor

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
)

// 默认值。
const (
	// DefaultStderrLines 是内存里保留的 stderr 行数，用作错误摘要。
	DefaultStderrLines = 50
	// maxLineBytes 是单行 stderr 的上限，超出部分截断。
	maxLineBytes = 64 << 10
	// stderrDrainTimeout 是进程退出后等待 stderr 读完的最长时间（孙进程可能还开着管道）。
	stderrDrainTimeout = time.Second
)

// Spec 描述要启动的子进程。
type Spec struct {
	// Path 是可执行文件的绝对路径（命令查找由调用方完成）。
	Path string
	// Args 是参数，不含 argv[0]。
	Args []string
	// Dir 是工作目录（工作区）。
	Dir string
	// Env 是完整的环境变量，用 BuildEnv 生成。为 nil 时子进程得到空环境，绝不继承父进程的环境。
	Env []string
	// StderrLog 不为空时，stderr 追加写入这个文件（0600）。
	StderrLog string
	// StderrLines 是内存里保留的 stderr 行数，默认 50。
	StderrLines int
	// OnStderr 不为 nil 时，每读到一行 stderr（已脱敏）就调用一次，在读 stderr 的协程里执行。
	OnStderr func(line string)
}

// Process 是一个运行中的子进程。stdin、stdout 用来传 ACP 消息。
type Process struct {
	cmd *exec.Cmd

	// Stdin 写给子进程；Close 表示输入结束。
	Stdin io.WriteCloser
	// Stdout 读取子进程的输出，所有写端关闭后读到 EOF。
	Stdout io.ReadCloser

	pid       int
	pgid      int
	startedAt time.Time
	command   string

	tail       *ring
	exited     chan struct{}
	stderrDone chan struct{}
	done       chan struct{}
	state      *os.ProcessState
	waitErr    error
}

// Start 在新的进程组里启动子进程。
func Start(spec Spec) (*Process, error) {
	if !filepath.IsAbs(spec.Path) {
		return nil, fmt.Errorf("可执行文件必须是绝对路径：%q", spec.Path)
	}
	env := spec.Env
	if env == nil {
		env = []string{} // exec.Cmd 在 Env 为 nil 时会继承父进程的环境
	}
	var logFile *os.File
	if spec.StderrLog != "" {
		f, err := os.OpenFile(spec.StderrLog, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o600)
		if err != nil {
			return nil, fmt.Errorf("打开 stderr 日志失败：%w", err)
		}
		logFile = f
	}
	// 三个管道都用 *os.File：exec 不必起复制协程，进程退出时也不会提前关掉我们这一端，
	// 输出能完整读到 EOF。
	stdinR, stdinW, err := os.Pipe()
	if err != nil {
		closeAll(logFile)
		return nil, err
	}
	stdoutR, stdoutW, err := os.Pipe()
	if err != nil {
		closeAll(logFile, stdinR, stdinW)
		return nil, err
	}
	stderrR, stderrW, err := os.Pipe()
	if err != nil {
		closeAll(logFile, stdinR, stdinW, stdoutR, stdoutW)
		return nil, err
	}
	cmd := &exec.Cmd{
		Path:        spec.Path,
		Args:        append([]string{spec.Path}, spec.Args...),
		Dir:         spec.Dir,
		Env:         env,
		Stdin:       stdinR,
		Stdout:      stdoutW,
		Stderr:      stderrW,
		SysProcAttr: &syscall.SysProcAttr{Setpgid: true},
	}
	umaskMu.Lock()
	err = cmd.Start()
	umaskMu.Unlock()
	if err != nil {
		closeAll(logFile, stdinR, stdinW, stdoutR, stdoutW, stderrR, stderrW)
		return nil, fmt.Errorf("启动 %s 失败：%w", spec.Path, err)
	}
	startedAt := time.Now().UTC()
	// 子进程已经拿到了自己那一端，父进程关掉，EOF 才能传到。
	closeAll(stdinR, stdoutW, stderrW)

	lines := spec.StderrLines
	if lines <= 0 {
		lines = DefaultStderrLines
	}
	p := &Process{
		cmd:        cmd,
		Stdin:      stdinW,
		Stdout:     stdoutR,
		pid:        cmd.Process.Pid,
		pgid:       cmd.Process.Pid, // Setpgid 且 Pgid 为 0：新进程组的组号等于子进程的进程号
		startedAt:  startedAt,
		command:    strings.Join(cmd.Args, " "),
		tail:       newRing(lines),
		exited:     make(chan struct{}),
		stderrDone: make(chan struct{}),
		done:       make(chan struct{}),
	}
	go p.readStderr(stderrR, logFile, spec.OnStderr)
	go p.wait()
	return p, nil
}

func closeAll(fs ...*os.File) {
	for _, f := range fs {
		if f != nil {
			f.Close()
		}
	}
}

func (p *Process) wait() {
	err := p.cmd.Wait()
	p.state, p.waitErr = p.cmd.ProcessState, err
	close(p.exited)
	select {
	case <-p.stderrDone:
	case <-time.After(stderrDrainTimeout):
	}
	close(p.done)
}

func (p *Process) readStderr(r *os.File, logFile *os.File, onLine func(string)) {
	defer close(p.stderrDone)
	defer r.Close()
	if logFile != nil {
		defer logFile.Close()
	}
	br := bufio.NewReaderSize(r, 64<<10)
	var redactor stderrRedactor
	for {
		line, err := readLine(br)
		if line != "" || err == nil {
			line = redactor.redact(line)
			p.tail.add(line)
			if logFile != nil {
				logFile.WriteString(line + "\n")
			}
			if onLine != nil {
				onLine(line)
			}
		}
		if err != nil {
			return
		}
	}
}

// readLine 读一行（去掉换行符），超过 maxLineBytes 的部分丢弃。
func readLine(br *bufio.Reader) (string, error) {
	var b strings.Builder
	for {
		chunk, isPrefix, err := br.ReadLine()
		if b.Len() < maxLineBytes {
			room := maxLineBytes - b.Len()
			if len(chunk) > room {
				chunk = chunk[:room]
			}
			b.Write(chunk)
		}
		if err != nil {
			return b.String(), err
		}
		if !isPrefix {
			return b.String(), nil
		}
	}
}

// PID 返回子进程的进程号。
func (p *Process) PID() int { return p.pid }

// PGID 返回子进程所在进程组的组号。
func (p *Process) PGID() int { return p.pgid }

// Record 返回写入 processes 表所需的信息。
func (p *Process) Record() Record {
	return Record{PID: p.pid, PGID: p.pgid, StartedAt: p.startedAt, Command: p.command}
}

// Exited 在子进程退出（已回收）后关闭。
func (p *Process) Exited() <-chan struct{} { return p.exited }

// Done 在子进程退出且 stderr 读完（或等了 1 秒）后关闭；之后 StderrTail 是完整的。
func (p *Process) Done() <-chan struct{} { return p.done }

// Wait 等到 Done，返回退出状态；正常退出且退出码为 0 时 err 为 nil。
func (p *Process) Wait() (*os.ProcessState, error) {
	<-p.done
	return p.state, p.waitErr
}

// ExitState 返回退出状态；还没退出时为 nil。
func (p *Process) ExitState() *os.ProcessState {
	select {
	case <-p.exited:
		return p.state
	default:
		return nil
	}
}

// StderrTail 返回最近的 n 行 stderr（n 不超过保留的行数；n<=0 时返回全部保留的行）。
func (p *Process) StderrTail(n int) []string { return p.tail.last(n) }

// CloseStdin 关闭子进程的标准输入。
func (p *Process) CloseStdin() error { return p.Stdin.Close() }

// Signal 向整个进程组发信号。进程组已经不存在时返回 nil。
func (p *Process) Signal(sig syscall.Signal) error {
	err := syscall.Kill(-p.pgid, sig)
	if errors.Is(err, syscall.ESRCH) {
		return nil
	}
	return err
}

// Terminate 向进程组发 SIGTERM，等 grace；子进程或组里的其他进程还在就发 SIGKILL。
// 返回时子进程已经被回收。
func (p *Process) Terminate(grace time.Duration) {
	p.Signal(syscall.SIGTERM)
	deadline := time.Now().Add(grace)
	select {
	case <-p.exited:
	case <-time.After(grace):
	}
	// 子进程退出后，组里可能还有它留下的进程；组号在组内还有进程时不会被复用，可以放心发信号。
	if !groupGoneBy(p.pgid, deadline) {
		p.Signal(syscall.SIGKILL)
	}
	<-p.exited
	groupGoneBy(p.pgid, time.Now().Add(grace))
}

// Stop 是关闭执行器时的进程层面顺序：关闭 stdin，等 stdinGrace 让它自己退出；
// 然后 Terminate(termGrace)。
func (p *Process) Stop(stdinGrace, termGrace time.Duration) {
	p.CloseStdin()
	select {
	case <-p.exited:
		if groupGoneBy(p.pgid, time.Now()) {
			return
		}
	case <-time.After(stdinGrace):
	}
	p.Terminate(termGrace)
}

// StopContext 和 Stop 一样，但 ctx 结束时不再等待，立即向进程组发 SIGKILL（服务退出时用）。
// 返回时子进程已经被回收。
func (p *Process) StopContext(ctx context.Context, stdinGrace, termGrace time.Duration) {
	p.CloseStdin()
	if p.waitExit(ctx, stdinGrace) && groupGoneBy(p.pgid, time.Now()) {
		return
	}
	if ctx.Err() == nil {
		p.Signal(syscall.SIGTERM)
		deadline := time.Now().Add(termGrace)
		p.waitExit(ctx, termGrace)
		if ctx.Err() == nil && groupGoneBy(p.pgid, deadline) {
			<-p.exited
			return
		}
	}
	p.Signal(syscall.SIGKILL)
	<-p.exited
	groupGoneBy(p.pgid, time.Now().Add(time.Second))
}

// Kill 立即向进程组发 SIGKILL 并等子进程被回收。
func (p *Process) Kill() {
	p.Signal(syscall.SIGKILL)
	<-p.exited
}

// waitExit 等子进程退出，最多等 d 或到 ctx 结束；退出了返回 true。
func (p *Process) waitExit(ctx context.Context, d time.Duration) bool {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-p.exited:
		return true
	case <-t.C:
	case <-ctx.Done():
	}
	select {
	case <-p.exited:
		return true
	default:
		return false
	}
}

// GroupAlive 报告进程组是否还存在（kill(-pgid, 0) 成功）。
func GroupAlive(pgid int) bool {
	if pgid <= 1 {
		return false
	}
	err := syscall.Kill(-pgid, 0)
	return err == nil || errors.Is(err, syscall.EPERM)
}

// groupGoneBy 轮询到 deadline，进程组消失时返回 true。
func groupGoneBy(pgid int, deadline time.Time) bool {
	for {
		if !GroupAlive(pgid) {
			return true
		}
		if !time.Now().Before(deadline) {
			return false
		}
		time.Sleep(20 * time.Millisecond)
	}
}

// ring 是固定容量的行缓冲。
type ring struct {
	mu    sync.Mutex
	lines []string
	next  int
	full  bool
}

func newRing(n int) *ring { return &ring{lines: make([]string, n)} }

func (r *ring) add(line string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.lines[r.next] = line
	r.next = (r.next + 1) % len(r.lines)
	if r.next == 0 {
		r.full = true
	}
}

func (r *ring) last(n int) []string {
	r.mu.Lock()
	defer r.mu.Unlock()
	var all []string
	if r.full {
		all = append(append(all, r.lines[r.next:]...), r.lines[:r.next]...)
	} else {
		all = append(all, r.lines[:r.next]...)
	}
	if n > 0 && n < len(all) {
		all = all[len(all)-n:]
	}
	return all
}

// umaskMu 串行化临时修改 umask 的区间和启动子进程：umask 是进程级的，修改期间启动的子进程会继承它
// （例如执行器继承了 0177，建出的目录没有 x 位，自己都进不去）。
var umaskMu sync.Mutex

// WithUmask 把 umask 临时设为 mask 后执行 fn（例如创建只有自己能访问的 socket），期间 Start 不会启动子进程。
func WithUmask(mask int, fn func()) {
	umaskMu.Lock()
	defer umaskMu.Unlock()
	old := syscall.Umask(mask)
	defer syscall.Umask(old)
	fn()
}
