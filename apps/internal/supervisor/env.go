//go:build unix

package supervisor

import (
	"slices"
	"strings"
)

// BuildEnv 从 base（通常是 os.Environ()）里只挑出 allow 和 pass 列出的变量，再应用 set，返回排好序的 KEY=VALUE 列表。
//
// allow 是 agent_env.allow 的基础白名单，pass 和 set 来自注册表里该执行器的 env。
// 其他变量一律不传，包括宿主 AI 工具自己的会话变量和各种 API key。
func BuildEnv(base []string, allow, pass []string, set map[string]string) []string {
	keep := make(map[string]bool, len(allow)+len(pass))
	for _, name := range allow {
		keep[name] = true
	}
	for _, name := range pass {
		keep[name] = true
	}
	vals := map[string]string{}
	for _, kv := range base {
		name, value, ok := strings.Cut(kv, "=")
		if !ok || name == "" || !keep[name] {
			continue
		}
		if _, dup := vals[name]; !dup {
			vals[name] = value
		}
	}
	for name, value := range set {
		vals[name] = value
	}
	out := make([]string, 0, len(vals))
	for name, value := range vals {
		out = append(out, name+"="+value)
	}
	slices.Sort(out)
	return out
}

// EnvNames 返回 KEY=VALUE 列表里的变量名（日志和测试只看名字，不看值）。
func EnvNames(env []string) []string {
	names := make([]string, 0, len(env))
	for _, kv := range env {
		name, _, _ := strings.Cut(kv, "=")
		names = append(names, name)
	}
	slices.Sort(names)
	return names
}
