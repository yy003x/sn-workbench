package config

import (
	"fmt"
	"strings"
	"time"

	"go.yaml.in/yaml/v3"
)

// Duration 是配置里的时长，写法同 time.ParseDuration，例如 15m、10m、30s。
type Duration time.Duration

// UnmarshalYAML 解析时长字符串。
func (d *Duration) UnmarshalYAML(node *yaml.Node) error {
	var s string
	if err := node.Decode(&s); err != nil {
		return fmt.Errorf("第 %d 行：时长必须写成字符串，例如 15m", node.Line)
	}
	v, err := time.ParseDuration(strings.TrimSpace(s))
	if err != nil {
		return fmt.Errorf("第 %d 行：时长 %q 无效（写法如 30s、15m、1h）", node.Line, s)
	}
	*d = Duration(v)
	return nil
}

// MarshalYAML 输出紧凑的时长字符串。
func (d Duration) MarshalYAML() (any, error) { return d.String(), nil }

// D 返回 time.Duration。
func (d Duration) D() time.Duration { return time.Duration(d) }

// String 返回紧凑写法：15m0s 写成 15m，1h0m0s 写成 1h。
func (d Duration) String() string { return FormatDuration(time.Duration(d)) }

// FormatDuration 返回紧凑的时长写法，去掉末尾为 0 的分和秒。
func FormatDuration(d time.Duration) string {
	s := d.String()
	if strings.HasSuffix(s, "m0s") {
		s = strings.TrimSuffix(s, "0s")
	}
	if strings.HasSuffix(s, "h0m") {
		s = strings.TrimSuffix(s, "0m")
	}
	return s
}
