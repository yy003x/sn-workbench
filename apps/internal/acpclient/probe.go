package acpclient

import (
	"context"
	"fmt"
)

// ProbeResult 是能力探测的结果。
type ProbeResult struct {
	Initialize *InitializeResult
	// Modes 是 session/new 返回的原生模式；执行器没有原生模式时为 nil。
	Modes         *ModeState
	ConfigOptions []ConfigOption
}

// Probe 做一次能力探测（执行计划 §10）：initialize，在 cwd 下 session/new（带上 meta），读取能力、原生模式和配置项，
// 执行器支持时再用 session/close 关闭这个会话。进程由调用方结束。
func (c *Conn) Probe(ctx context.Context, cwd string, meta Meta) (*ProbeResult, error) {
	init, err := c.Initialize(ctx)
	if err != nil {
		return nil, fmt.Errorf("initialize 失败：%w", err)
	}
	setup, err := c.NewSession(ctx, cwd, meta)
	if err != nil {
		return &ProbeResult{Initialize: init}, fmt.Errorf("session/new 失败：%w", err)
	}
	res := &ProbeResult{Initialize: init, Modes: setup.Modes, ConfigOptions: setup.ConfigOptions}
	if init.Capabilities.CloseSession {
		// 关闭失败不影响探测结果：进程随后就会结束。
		_ = c.CloseSession(ctx, setup.SessionID)
	}
	return res, nil
}

// RejectingHandler 是不接受任何客户端操作的 Handler（能力探测用）：
// 审批一律回复 cancelled，fs 读写一律拒绝，update 丢弃。
type RejectingHandler struct{}

// Update 丢弃 update。
func (RejectingHandler) Update(string, Update) {}

// RequestPermission 回复 cancelled。
func (RejectingHandler) RequestPermission(context.Context, PermissionRequest) (PermissionOutcome, error) {
	return PermissionOutcome{Cancelled: true}, nil
}

// ReadTextFile 拒绝读取。
func (RejectingHandler) ReadTextFile(context.Context, ReadRequest) (string, error) {
	return "", &Error{Code: CodeInvalidRequest, Message: "file access is not available during capability probing"}
}

// WriteTextFile 拒绝写入。
func (RejectingHandler) WriteTextFile(context.Context, WriteRequest) error {
	return &Error{Code: CodeInvalidRequest, Message: "file access is not available during capability probing"}
}
