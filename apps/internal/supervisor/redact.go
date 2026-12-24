//go:build unix

package supervisor

import (
	"regexp"
	"strings"
)

var privateKeyBegin = regexp.MustCompile(`-----BEGIN ([A-Z0-9 ]*PRIVATE KEY)-----`)

// 每条 stderr 流单独保存 PEM 结束标记。缺少结束标记时后续内容也不能直接输出。
type stderrRedactor struct {
	end string
}

func (r *stderrRedactor) redact(line string) string {
	var b strings.Builder
	for {
		if r.end != "" {
			_, rest, found := strings.Cut(line, r.end)
			if !found {
				return b.String()
			}
			line, r.end = rest, ""
		}
		match := privateKeyBegin.FindStringSubmatchIndex(line)
		if match == nil {
			b.WriteString(redactSecrets(line))
			return b.String()
		}
		b.WriteString(redactSecrets(line[:match[0]]))
		b.WriteString("[REDACTED PRIVATE KEY]")
		r.end = "-----END " + line[match[2]:match[3]] + "-----"
		line = line[match[1]:]
	}
}

// 常见的密钥格式。执行器的 stderr 在落盘和进入事件之前先过一遍。
var secretPatterns = []struct {
	re   *regexp.Regexp
	repl string
}{
	{regexp.MustCompile(`\bsk-[A-Za-z0-9_\-]{16,}`), "[REDACTED]"},
	{regexp.MustCompile(`\bgh[pousr]_[A-Za-z0-9]{20,}`), "[REDACTED]"},
	{regexp.MustCompile(`\bgithub_pat_[A-Za-z0-9_]{20,}`), "[REDACTED]"},
	{regexp.MustCompile(`\bxox[abprs]-[A-Za-z0-9\-]{10,}`), "[REDACTED]"},
	{regexp.MustCompile(`\bAKIA[0-9A-Z]{16}\b`), "[REDACTED]"},
	{regexp.MustCompile(`\bAIza[0-9A-Za-z_\-]{35}`), "[REDACTED]"},
	{regexp.MustCompile(`(?i)(\bbearer\s+)[A-Za-z0-9._~+/=\-]{16,}`), "${1}[REDACTED]"},
	{regexp.MustCompile(`(?i)(\b[A-Za-z0-9_]*(?:api[_-]?key|secret|token|password)[A-Za-z0-9_]*["']?\s*[:=]\s*["']?)[^\s"',;]{8,}`), "${1}[REDACTED]"},
}

// Redact 把一行文本里常见格式的密钥替换成 [REDACTED]。
func Redact(line string) string {
	var r stderrRedactor
	return r.redact(line)
}

func redactSecrets(line string) string {
	for _, p := range secretPatterns {
		line = p.re.ReplaceAllString(line, p.repl)
	}
	return line
}
