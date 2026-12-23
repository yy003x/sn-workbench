package apitypes

import (
	"errors"
	"fmt"
	"net/http"

	"sn-workbench/apps/internal/workspace"
)

// ProblemContentType 是错误响应的媒体类型（RFC 9457）。
const ProblemContentType = "application/problem+json"

// 错误码（执行计划 §8）。
const (
	// 400
	CodeInvalidRequest      = "invalid_request"
	CodeUnknownAgent        = "unknown_agent"
	CodeAgentUnavailable    = "agent_unavailable"
	CodeWorkspaceNotAllowed = "workspace_not_allowed"
	CodeWorkspaceNotFound   = "workspace_not_found"
	CodeModeNotSupported    = "mode_not_supported"
	CodeOptionUnsupported   = "option_unsupported"
	CodeInvalidOptionValue  = "invalid_option_value"
	CodePromptTooLarge      = "prompt_too_large"
	// 401
	CodeUnauthorized = "unauthorized"
	// 403
	CodeForbiddenHost   = "forbidden_host"
	CodeForbiddenOrigin = "forbidden_origin"
	// 404
	CodeNotFound = "not_found"
	// 409
	CodeSessionBusy          = "session_busy"
	CodeSessionClosed        = "session_closed"
	CodeResumeUnsupported    = "resume_unsupported"
	CodePermissionNotPending = "permission_not_pending"
	// 413
	CodePayloadTooLarge = "payload_too_large"
	// 415
	CodeUnsupportedMediaType = "unsupported_media_type"
	// 429
	CodeQueueFull = "queue_full"
	// 500
	CodeInternal = "internal"
)

// 执行计划 §8 没有列出、由服务层补充的错误码。
const (
	// CodeValidationFailed 是 Huma 请求校验失败（422，包括未知字段）。
	CodeValidationFailed = "validation_failed"
	// CodeMethodNotAllowed 是路径存在但方法不对（405）。
	CodeMethodNotAllowed = "method_not_allowed"
	// CodeTCPDisabled 表示没有开 TCP 监听，无法生成网页登录地址（409）。
	CodeTCPDisabled = "tcp_disabled"
	// CodeRequestTimeout 是读取请求体超时（408）。
	CodeRequestTimeout = "request_timeout"
	// CodeConflict 是没有更具体错误码的 409。
	CodeConflict = "conflict"
	// CodeForbidden 是没有更具体错误码的 403。
	CodeForbidden = "forbidden"
	// CodeTooManyRequests 是没有更具体错误码的 429。
	CodeTooManyRequests = "too_many_requests"
	// CodeUnavailable 是服务暂时不可用，例如正在退出（503）。
	CodeUnavailable = "unavailable"
	// CodeNotAcceptable 是无法按 Accept 返回（406）。
	CodeNotAcceptable = "not_acceptable"
)

// Problem 是统一的错误响应（application/problem+json）。
type Problem struct {
	Type   string `json:"type" doc:"错误类型的 URI；没有专门说明时为 about:blank" example:"about:blank"`
	Title  string `json:"title" doc:"HTTP 状态的简短说明" example:"Bad Request"`
	Status int    `json:"status" example:"400"`
	Detail string `json:"detail" doc:"给人看的具体说明"`
	Code   string `json:"code" doc:"给程序判断的错误码，例如 workspace_not_allowed、session_busy" example:"invalid_request"`
	// Errors 是请求校验失败时的逐项说明。
	Errors []ProblemDetail `json:"errors,omitempty" doc:"请求校验失败时的逐项说明"`
}

// ProblemDetail 是一项校验错误。
type ProblemDetail struct {
	Message  string `json:"message"`
	Location string `json:"location,omitempty" doc:"出错的位置，例如 body.mode、query.path"`
	Value    any    `json:"value,omitempty"`
}

// NewProblem 构造一个错误；code 为空时按状态码取默认错误码。
func NewProblem(status int, code, detail string) *Problem {
	if code == "" {
		code = DefaultCode(status)
	}
	return &Problem{Type: "about:blank", Title: http.StatusText(status), Status: status, Detail: detail, Code: code}
}

// Problemf 是带格式化说明的 NewProblem。
func Problemf(status int, code, format string, args ...any) *Problem {
	return NewProblem(status, code, fmt.Sprintf(format, args...))
}

// Error 实现 error。
func (p *Problem) Error() string {
	if p.Detail != "" {
		return p.Code + ": " + p.Detail
	}
	return p.Code
}

// GetStatus 返回 HTTP 状态码（实现 huma.StatusError）。
func (p *Problem) GetStatus() int { return p.Status }

// ContentType 让 Huma 以 application/problem+json 返回错误（实现 huma.ContentTypeFilter）。
func (p *Problem) ContentType(string) string { return ProblemContentType }

// DefaultCode 返回状态码对应的默认错误码。
func DefaultCode(status int) string {
	switch status {
	case http.StatusBadRequest:
		return CodeInvalidRequest
	case http.StatusUnauthorized:
		return CodeUnauthorized
	case http.StatusForbidden:
		return CodeForbidden
	case http.StatusNotFound:
		return CodeNotFound
	case http.StatusMethodNotAllowed:
		return CodeMethodNotAllowed
	case http.StatusNotAcceptable:
		return CodeNotAcceptable
	case http.StatusRequestTimeout:
		return CodeRequestTimeout
	case http.StatusConflict:
		return CodeConflict
	case http.StatusRequestEntityTooLarge:
		return CodePayloadTooLarge
	case http.StatusUnsupportedMediaType:
		return CodeUnsupportedMediaType
	case http.StatusUnprocessableEntity:
		return CodeValidationFailed
	case http.StatusTooManyRequests:
		return CodeTooManyRequests
	case http.StatusServiceUnavailable:
		return CodeUnavailable
	}
	if status >= 500 {
		return CodeInternal
	}
	return CodeInvalidRequest
}

// WorkspaceProblem 把 workspace 包的错误转换为 API 错误；不认识的错误原样返回（记日志并返回 500）。
func WorkspaceProblem(err error) error {
	switch {
	case errors.Is(err, workspace.ErrNotAllowed):
		return NewProblem(http.StatusBadRequest, CodeWorkspaceNotAllowed, "路径不在允许的工作区根目录内（workspace_roots）")
	case errors.Is(err, workspace.ErrNotFound):
		return NewProblem(http.StatusBadRequest, CodeWorkspaceNotFound, "路径不存在")
	case errors.Is(err, workspace.ErrNotDir):
		return NewProblem(http.StatusBadRequest, CodeInvalidRequest, "路径不是目录")
	case errors.Is(err, workspace.ErrNotAbs):
		return NewProblem(http.StatusBadRequest, CodeInvalidRequest, "路径必须是绝对路径")
	}
	return err
}
