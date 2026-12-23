//go:build e2e

package e2e

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	acp "github.com/coder/acp-go-sdk"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/testutil"
)

// editorClient 是用 coder/acp-go-sdk 实现的编辑器端：记录 update 和审批请求，审批时选 allow_once。
type editorClient struct {
	mu    sync.Mutex
	text  strings.Builder
	perms []acp.RequestPermissionRequest
	chunk chan struct{}
}

var _ acp.Client = (*editorClient)(nil)

func (c *editorClient) RequestPermission(_ context.Context, p acp.RequestPermissionRequest) (acp.RequestPermissionResponse, error) {
	c.mu.Lock()
	c.perms = append(c.perms, p)
	c.mu.Unlock()
	for _, o := range p.Options {
		if o.Kind == acp.PermissionOptionKindAllowOnce {
			return acp.RequestPermissionResponse{Outcome: acp.RequestPermissionOutcome{
				Selected: &acp.RequestPermissionOutcomeSelected{OptionId: o.OptionId},
			}}, nil
		}
	}
	return acp.RequestPermissionResponse{Outcome: acp.RequestPermissionOutcome{Cancelled: &acp.RequestPermissionOutcomeCancelled{}}}, nil
}

func (c *editorClient) SessionUpdate(_ context.Context, n acp.SessionNotification) error {
	if u := n.Update.AgentMessageChunk; u != nil && u.Content.Text != nil {
		c.mu.Lock()
		c.text.WriteString(u.Content.Text.Text)
		c.mu.Unlock()
		select {
		case c.chunk <- struct{}{}:
		default:
		}
	}
	return nil
}

func (c *editorClient) takeText() string {
	c.mu.Lock()
	defer c.mu.Unlock()
	s := c.text.String()
	c.text.Reset()
	return s
}

func (c *editorClient) peekText() string {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.text.String()
}

func (c *editorClient) permissions() []acp.RequestPermissionRequest {
	c.mu.Lock()
	defer c.mu.Unlock()
	return append([]acp.RequestPermissionRequest(nil), c.perms...)
}

func (*editorClient) ReadTextFile(context.Context, acp.ReadTextFileRequest) (acp.ReadTextFileResponse, error) {
	return acp.ReadTextFileResponse{}, acp.NewMethodNotFound("fs/read_text_file")
}

func (*editorClient) WriteTextFile(context.Context, acp.WriteTextFileRequest) (acp.WriteTextFileResponse, error) {
	return acp.WriteTextFileResponse{}, acp.NewMethodNotFound("fs/write_text_file")
}

func (*editorClient) CreateElicitation(context.Context, acp.CreateElicitationRequest) (acp.CreateElicitationResponse, error) {
	return acp.CreateElicitationResponse{}, acp.NewMethodNotFound("elicitation/create")
}

func (*editorClient) CompleteElicitation(context.Context, acp.CompleteElicitationNotification) error {
	return nil
}

func (*editorClient) CreateTerminal(context.Context, acp.CreateTerminalRequest) (acp.CreateTerminalResponse, error) {
	return acp.CreateTerminalResponse{}, acp.NewMethodNotFound("terminal/create")
}

func (*editorClient) KillTerminal(context.Context, acp.KillTerminalRequest) (acp.KillTerminalResponse, error) {
	return acp.KillTerminalResponse{}, acp.NewMethodNotFound("terminal/kill")
}

func (*editorClient) TerminalOutput(context.Context, acp.TerminalOutputRequest) (acp.TerminalOutputResponse, error) {
	return acp.TerminalOutputResponse{}, acp.NewMethodNotFound("terminal/output")
}

func (*editorClient) ReleaseTerminal(context.Context, acp.ReleaseTerminalRequest) (acp.ReleaseTerminalResponse, error) {
	return acp.ReleaseTerminalResponse{}, acp.NewMethodNotFound("terminal/release")
}

func (*editorClient) WaitForTerminalExit(context.Context, acp.WaitForTerminalExitRequest) (acp.WaitForTerminalExitResponse, error) {
	return acp.WaitForTerminalExitResponse{}, acp.NewMethodNotFound("terminal/wait_for_exit")
}

// 编辑器桥：用 coder/acp-go-sdk 作为独立实现的客户端，驱动 sn-workbench acp --agent mock，
// 走一遍 initialize、session/new、session/prompt（审批转发）、session/cancel，最后用 API 确认会话存在；
// 桥的 stdout 只有 JSON-RPC 消息。
func TestEditorBridge(t *testing.T) {
	t.Parallel()
	main := filepath.Join(testutil.RepoRoot(t), "clients", "editor", "dist", "main.js")
	if _, err := os.Stat(main); err != nil {
		t.Fatalf("未构建：%s 不存在，先在仓库根目录运行 make build（编辑器桥）", main)
	}
	s := newServer(t, serverOptions{})
	s.start()

	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	cmd := exec.CommandContext(ctx, s.bin, append(append([]string{}, s.global...), "acp", "--agent", "mock", "--verbose")...)
	cmd.Env = s.env
	cmd.Dir = s.base
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	stdoutPipe, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	var stderr bytes.Buffer
	stdout := &lockedWriter{w: &bytes.Buffer{}}
	cmd.Stderr = &stderr
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	exited := make(chan error, 1)
	go func() { exited <- cmd.Wait() }()
	defer func() {
		if t.Failed() {
			t.Logf("sn-workbench acp 的 stderr：\n%s", stderr.String())
		}
	}()

	client := &editorClient{chunk: make(chan struct{}, 1)}
	conn := acp.NewClientSideConnection(client, stdin, io.TeeReader(stdoutPipe, stdout))

	init, err := conn.Initialize(ctx, acp.InitializeRequest{
		ProtocolVersion: acp.ProtocolVersionNumber,
		ClientInfo:      &acp.Implementation{Name: "snw-e2e", Version: "1"},
	})
	if err != nil {
		t.Fatalf("initialize：%v", err)
	}
	if init.ProtocolVersion != acp.ProtocolVersionNumber || !init.AgentCapabilities.LoadSession {
		t.Errorf("initialize = %+v", init)
	}

	sess, err := conn.NewSession(ctx, acp.NewSessionRequest{Cwd: s.ws, McpServers: []acp.McpServer{}})
	if err != nil {
		t.Fatalf("session/new：%v", err)
	}
	sid := string(sess.SessionId)

	// 审批：mock 的 edit-in 在 ask 下申请审批，桥转给编辑器，编辑器选 allow_once。
	res, err := conn.Prompt(ctx, acp.PromptRequest{SessionId: sess.SessionId, Prompt: []acp.ContentBlock{acp.TextBlock("scenario:edit-in")}})
	if err != nil {
		t.Fatalf("session/prompt：%v", err)
	}
	if text := client.takeText(); res.StopReason != acp.StopReasonEndTurn || !strings.HasPrefix(text, "edit-in: allowed") {
		t.Errorf("edit-in：stopReason=%s text=%q", res.StopReason, text)
	}
	if perms := client.permissions(); len(perms) != 1 || string(perms[0].SessionId) != sid {
		t.Errorf("审批请求 = %+v", perms)
	}
	if _, err := os.Stat(filepath.Join(s.ws, "mock.txt")); err != nil {
		t.Errorf("允许后应写入 mock.txt：%v", err)
	}

	// 取消：slow 输出第一个片段后发 session/cancel，这一轮以 cancelled 结束。
	done := make(chan acp.PromptResponse, 1)
	errc := make(chan error, 1)
	go func() {
		r, err := conn.Prompt(ctx, acp.PromptRequest{SessionId: sess.SessionId, Prompt: []acp.ContentBlock{acp.TextBlock("scenario:slow")}})
		if err != nil {
			errc <- err
			return
		}
		done <- r
	}()
	// 等到 slow 的片段（tick）真的到了再取消：取消要在这一轮开始之后发。
	deadline := time.After(30 * time.Second)
	for ticked := false; !ticked; {
		select {
		case <-client.chunk:
			ticked = strings.Contains(client.peekText(), "tick")
		case err := <-errc:
			t.Fatalf("slow：%v", err)
		case <-deadline:
			t.Fatal("slow 没有输出")
		}
	}
	if err := conn.Cancel(ctx, acp.CancelNotification{SessionId: sess.SessionId}); err != nil {
		t.Fatal(err)
	}
	select {
	case r := <-done:
		if r.StopReason != acp.StopReasonCancelled {
			t.Errorf("取消后的 stopReason = %s", r.StopReason)
		}
	case err := <-errc:
		t.Fatalf("取消后 session/prompt 出错：%v", err)
	case <-time.After(30 * time.Second):
		t.Fatal("取消后 session/prompt 没有返回")
	}

	// 关闭 stdin，桥退出。
	stdin.Close()
	select {
	case <-exited:
	case <-time.After(15 * time.Second):
		cmd.Process.Kill()
		t.Error("关闭 stdin 后 sn-workbench acp 没有退出")
	}

	// stdout 只有 JSON-RPC 消息。
	select {
	case <-conn.Done():
	case <-time.After(5 * time.Second):
		t.Error("桥退出后连接没有结束")
	}
	sc := bufio.NewScanner(bytes.NewReader(stdout.bytes()))
	sc.Buffer(make([]byte, 0, 64<<10), 16<<20)
	lines := 0
	for sc.Scan() {
		line := sc.Bytes()
		if len(bytes.TrimSpace(line)) == 0 {
			continue
		}
		lines++
		var m struct {
			JSONRPC string `json:"jsonrpc"`
		}
		if err := json.Unmarshal(line, &m); err != nil || m.JSONRPC != "2.0" {
			t.Errorf("stdout 里有不是 JSON-RPC 的内容：%q", line)
		}
	}
	if lines == 0 {
		t.Error("stdout 没有任何消息")
	}

	// 用 API 确认会话存在：编辑器看到的 sessionId 就是服务层的会话 id。
	d := s.detail(viaUnix, sid)
	if d.Session.Agent != "mock" || d.Session.Workspace != s.ws || d.Session.Mode != "ask" || len(d.Turns) != 2 {
		t.Fatalf("会话 = %+v", d)
	}
	if d.Turns[0].Status != apitypes.TurnSucceeded || d.Turns[1].Status != apitypes.TurnCanceled {
		t.Errorf("轮次 = %s, %s", d.Turns[0].Status, d.Turns[1].Status)
	}
	var list apitypes.SessionList
	s.call(request{via: viaUnix, method: "GET", path: "/api/sessions?agent=mock"}, http.StatusOK, &list)
	if len(list.Sessions) != 1 || list.Sessions[0].ID != sid {
		t.Errorf("会话列表 = %+v", list.Sessions)
	}
}

// lockedWriter 让 TeeReader 写入的缓冲区可以在别的 goroutine 里读。
type lockedWriter struct {
	mu sync.Mutex
	w  *bytes.Buffer
}

func (l *lockedWriter) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.w.Write(p)
}

func (l *lockedWriter) bytes() []byte {
	l.mu.Lock()
	defer l.mu.Unlock()
	return bytes.Clone(l.w.Bytes())
}
