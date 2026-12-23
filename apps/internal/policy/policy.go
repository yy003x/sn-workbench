// Package policy 是权限决策（执行计划 §9）：
//
//   - Decide 按权限档、工具调用的 kind 和路径，决定允许、拒绝还是问用户；
//   - PickOption 按决定选出回复执行器的选项（只选 allow_once 或 reject_once）；
//   - ReadTextFile、WriteTextFile 是执行器经客户端读写文件（fs/read_text_file、fs/write_text_file）的规则和实现。
//
// 判断路径是否在工作区内时，路径已存在的部分先解析符号链接，再做前缀判断（filepath.Rel 的结果不能以 .. 开头）。
package policy

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
)

// 服务层的四个权限档（与执行器注册表的 modes 一致）。
const (
	TierReadOnly       = "read-only"
	TierWorkspaceWrite = "workspace-write"
	TierAsk            = "ask"
	TierFullAccess     = "full-access"
)

// 工具调用的 kind（ACP ToolKind）。未知的 kind 按 other 处理。
const (
	KindRead       = "read"
	KindEdit       = "edit"
	KindDelete     = "delete"
	KindMove       = "move"
	KindSearch     = "search"
	KindExecute    = "execute"
	KindThink      = "think"
	KindFetch      = "fetch"
	KindSwitchMode = "switch_mode"
	KindOther      = "other"
)

// Kinds 列出全部 kind，顺序与 ACP 一致。
var Kinds = []string{KindRead, KindEdit, KindDelete, KindMove, KindSearch, KindExecute, KindThink, KindFetch, KindSwitchMode, KindOther}

// 审批选项的 kind（ACP PermissionOptionKind）。
const (
	OptionAllowOnce    = "allow_once"
	OptionAllowAlways  = "allow_always"
	OptionRejectOnce   = "reject_once"
	OptionRejectAlways = "reject_always"
)

// Decision 是对一个审批请求的决定。
type Decision int

const (
	// Reject 表示由服务层拒绝。
	Reject Decision = iota
	// Allow 表示由服务层允许。
	Allow
	// Ask 表示交给用户决定。
	Ask
)

func (d Decision) String() string {
	switch d {
	case Allow:
		return "allow"
	case Ask:
		return "ask"
	}
	return "reject"
}

// Request 是决策的输入。
type Request struct {
	// Tier 是会话的权限档；不认识的档位一律拒绝。
	Tier string
	// Kind 是工具调用的 kind；为空或不认识时按 other 处理。
	Kind string
	// Locations 是工具调用涉及的路径。
	Locations []string
	// Workspace 是会话的工作区（绝对路径）。
	Workspace string
	// AllowFetch 是 policy.allow_fetch。
	AllowFetch bool
}

// NormalizeKind 把不认识的 kind 归为 other。
func NormalizeKind(kind string) string {
	for _, k := range Kinds {
		if k == kind {
			return kind
		}
	}
	return KindOther
}

// Decide 按执行计划 §9 的决策表做决定。
//
//	| kind                                  | read-only | workspace-write | ask   | full-access |
//	| read、search、think                    | 允许      | 允许            | 允许  | 允许        |
//	| fetch                                 | 拒绝*     | 拒绝*           | 问    | 允许        |
//	| edit、delete、move，路径全在工作区内    | 拒绝      | 允许            | 问    | 允许        |
//	| edit、delete、move，有路径在外或没给路径 | 拒绝      | 拒绝            | 拒绝  | 允许        |
//	| execute、switch_mode、other           | 拒绝      | 拒绝            | 问    | 允许        |
//
// * allow_fetch 为 true 时允许。
func Decide(r Request) Decision {
	switch r.Tier {
	case TierReadOnly, TierWorkspaceWrite, TierAsk, TierFullAccess:
	default:
		return Reject
	}
	kind := NormalizeKind(r.Kind)
	switch kind {
	case KindRead, KindSearch, KindThink:
		return Allow
	}
	if r.Tier == TierFullAccess {
		return Allow
	}
	switch kind {
	case KindFetch:
		if r.Tier == TierAsk {
			return Ask
		}
		if r.AllowFetch {
			return Allow
		}
		return Reject
	case KindEdit, KindDelete, KindMove:
		if !AllWithin(r.Workspace, r.Locations) {
			return Reject
		}
		switch r.Tier {
		case TierWorkspaceWrite:
			return Allow
		case TierAsk:
			return Ask
		}
		return Reject
	}
	// execute、switch_mode、other
	if r.Tier == TierAsk {
		return Ask
	}
	return Reject
}

// Option 是执行器给出的一个审批选项。
type Option struct {
	ID   string
	Kind string
}

// PickOption 按决定选出回复执行器的选项：允许时选第一个 allow_once，拒绝时选第一个 reject_once。
// 没有对应选项时 ok 为 false，调用方应回复 cancelled。
func PickOption(options []Option, allow bool) (id string, ok bool) {
	want := OptionRejectOnce
	if allow {
		want = OptionAllowOnce
	}
	for _, o := range options {
		if o.Kind == want {
			return o.ID, true
		}
	}
	return "", false
}

// AllWithin 报告 paths 是否非空且全部在工作区内。
func AllWithin(workspace string, paths []string) bool {
	if len(paths) == 0 {
		return false
	}
	for _, p := range paths {
		if !Within(workspace, p) {
			return false
		}
	}
	return true
}

// Within 报告 p 是否在工作区内（含工作区本身）。p 必须是绝对路径；已存在的部分先解析符号链接。
func Within(workspace, p string) bool {
	_, err := ResolveInside(workspace, p)
	return err == nil
}

// ErrOutside 表示路径不在工作区内（包括经符号链接逃出工作区、相对路径和无法解析的路径）。
var ErrOutside = errors.New("路径不在工作区内")

// ResolveInside 解析 p（已存在部分的符号链接）并确认它在工作区内，返回解析后的路径。
// 含 .. 段的路径一律算在工作区外，见 hasDotDot。
func ResolveInside(workspace, p string) (string, error) {
	if workspace == "" || !filepath.IsAbs(workspace) || !filepath.IsAbs(p) || hasDotDot(p) {
		return "", ErrOutside
	}
	ws, err := filepath.EvalSymlinks(filepath.Clean(workspace))
	if err != nil {
		return "", ErrOutside
	}
	resolved, err := ResolveExisting(p)
	if err != nil {
		return "", ErrOutside
	}
	rel, err := filepath.Rel(ws, resolved)
	if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
		return "", ErrOutside
	}
	return resolved, nil
}

// hasDotDot 报告路径里是否有 .. 段。词法清理会直接消掉 ..，操作系统却在解析符号链接之后才处理 ..：
// 工作区里的 link 指向工作区外的目录时，<工作区>/link/../x 词法上在工作区内，实际落在工作区外。
// 执行器自己按原路径操作，所以这类路径一律当作在工作区外。
func hasDotDot(p string) bool {
	for _, part := range strings.Split(filepath.ToSlash(p), "/") {
		if part == ".." {
			return true
		}
	}
	return false
}

// ResolveExisting 解析绝对路径 p 已存在部分的符号链接：从 p 向上找到第一个存在的路径，
// 解析它的符号链接，再接上后面不存在的部分。存在但无法解析（例如悬空的符号链接）时返回错误。
func ResolveExisting(p string) (string, error) {
	p = filepath.Clean(p)
	var rest []string
	cur := p
	for {
		_, err := os.Lstat(cur)
		if err == nil {
			real, err := filepath.EvalSymlinks(cur)
			if err != nil {
				return "", err
			}
			for i := len(rest) - 1; i >= 0; i-- {
				real = filepath.Join(real, rest[i])
			}
			return real, nil
		}
		if !errors.Is(err, fs.ErrNotExist) {
			return "", err
		}
		parent := filepath.Dir(cur)
		if parent == cur {
			return "", err
		}
		rest = append(rest, filepath.Base(cur))
		cur = parent
	}
}
