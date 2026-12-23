package session

import (
	"crypto/rand"
	"encoding/json"

	"sn-workbench/apps/internal/apitypes"
	"sn-workbench/apps/internal/store"
)

// ID 前缀（执行计划 §6）。
const (
	sessionPrefix    = "ses_"
	turnPrefix       = "trn_"
	permissionPrefix = "prm_"
)

func newID(prefix string) string { return prefix + rand.Text() }

// sessionView 把会话行和统计转换为 API 结构。
func sessionView(s store.Session, c store.SessionCount) apitypes.Session {
	return apitypes.Session{
		ID:                 s.ID,
		Agent:              s.AgentID,
		Workspace:          s.Workspace,
		Mode:               s.Mode,
		Model:              apitypes.OptString(s.Model),
		Effort:             apitypes.OptString(s.Effort),
		Title:              apitypes.OptString(s.Title),
		Status:             s.Status,
		ACPSessionID:       apitypes.OptString(s.ACPSessionID),
		LastError:          parseErrorInfo(s.LastError),
		CreatedAt:          apitypes.Time(s.CreatedAt),
		UpdatedAt:          apitypes.Time(s.UpdatedAt),
		ClosedAt:           apitypes.OptTime(s.ClosedAt),
		TurnCount:          c.Turns,
		PendingPermissions: c.PendingPermissions,
	}
}

// turnView 把轮次行转换为 API 结构。
func turnView(t store.Turn) apitypes.Turn {
	v := apitypes.Turn{
		ID:         t.ID,
		SessionID:  t.SessionID,
		Index:      t.Index,
		Prompt:     t.Prompt,
		Status:     t.Status,
		StopReason: apitypes.OptString(t.StopReason),
		Error:      parseErrorInfo(string(t.ErrorJSON)),
		Usage:      t.UsageJSON,
		CreatedAt:  apitypes.Time(t.CreatedAt),
		StartedAt:  apitypes.OptTime(t.StartedAt),
		FinishedAt: apitypes.OptTime(t.FinishedAt),
	}
	if finished(t.Status) {
		text := t.ResultText
		v.ResultText = &text
	}
	if len(v.Usage) == 0 {
		v.Usage = nil
	}
	return v
}

// permissionView 把审批行转换为 API 结构。
func permissionView(p store.Permission) apitypes.Permission {
	opts := []apitypes.PermissionOption{}
	json.Unmarshal(p.OptionsJSON, &opts)
	if opts == nil {
		opts = []apitypes.PermissionOption{}
	}
	toolCall := p.ToolCallJSON
	if len(toolCall) == 0 {
		toolCall = json.RawMessage("{}")
	}
	return apitypes.Permission{
		ID:               p.ID,
		SessionID:        p.SessionID,
		TurnID:           p.TurnID,
		ToolCall:         toolCall,
		Options:          opts,
		Status:           p.Status,
		DecisionOptionID: apitypes.OptString(p.DecisionOptionID),
		DecidedBy:        apitypes.OptString(p.DecidedBy),
		CreatedAt:        apitypes.Time(p.CreatedAt),
		ExpiresAt:        apitypes.OptTime(p.ExpiresAt),
		DecidedAt:        apitypes.OptTime(p.DecidedAt),
	}
}

// errorJSON 把错误编码为 error_json、last_error 列的内容。
func errorJSON(code, message string) string {
	b, _ := json.Marshal(apitypes.ErrorInfo{Code: code, Message: message})
	return string(b)
}

// parseErrorInfo 解析 error_json、last_error 列；不是 JSON 时整段作为 message。
func parseErrorInfo(s string) *apitypes.ErrorInfo {
	if s == "" || s == "null" {
		return nil
	}
	var e apitypes.ErrorInfo
	if json.Unmarshal([]byte(s), &e) == nil && e.Code != "" {
		return &e
	}
	return &apitypes.ErrorInfo{Code: "error", Message: s}
}

// finished 报告轮次是否已经结束。
func finished(status string) bool {
	switch status {
	case apitypes.TurnSucceeded, apitypes.TurnFailed, apitypes.TurnCanceled, apitypes.TurnInterrupted:
		return true
	}
	return false
}
