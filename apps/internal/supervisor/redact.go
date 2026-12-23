//go:build unix

package supervisor

import "regexp"

// 常见的密钥格式。执行器的 stderr 在落盘和进入事件之前先过一遍。
var secretPatterns = []struct {
	re   *regexp.Regexp
	repl string
}{
	{regexp.MustCompile(`-----BEGIN [A-Z ]*PRIVATE KEY-----.*`), "[REDACTED PRIVATE KEY]"},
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
	for _, p := range secretPatterns {
		line = p.re.ReplaceAllString(line, p.repl)
	}
	return line
}
