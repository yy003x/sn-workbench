//go:build unix

package session

import (
	"strings"
	"testing"
	"time"
	"unicode/utf8"
)

// agent.stderr 限速：任意 1 秒内最多 5 条，被略去的条数记在下一条发出的事件上。
func TestSessionStderrLimiter(t *testing.T) {
	var s stderrLimiter
	start := time.Unix(1000, 0)
	for i := range stderrPerSecond {
		if ok, dropped := s.allow(start.Add(time.Duration(i) * time.Millisecond)); !ok || dropped != 0 {
			t.Fatalf("第 %d 条：ok=%v dropped=%d", i, ok, dropped)
		}
	}
	for i := range 3 {
		if ok, _ := s.allow(start.Add(500*time.Millisecond + time.Duration(i)*time.Millisecond)); ok {
			t.Fatalf("1 秒内的第 %d 条不应发出", stderrPerSecond+i+1)
		}
	}
	// 最早的一条过了 1 秒之后又可以发，并带上略去的条数。
	if ok, dropped := s.allow(start.Add(time.Second)); !ok || dropped != 3 {
		t.Errorf("ok=%v dropped=%d，期望 true 3", ok, dropped)
	}
	if ok, dropped := s.allow(start.Add(time.Second + 2*time.Millisecond)); !ok || dropped != 0 {
		t.Errorf("ok=%v dropped=%d，期望 true 0", ok, dropped)
	}
}

func TestSessionTruncateUTF8(t *testing.T) {
	s := strings.Repeat("中", 1000) // 每个 3 字节
	got := truncateUTF8(s, stderrMaxBytes)
	if len(got) > stderrMaxBytes || !utf8.ValidString(got) || len(got) != stderrMaxBytes/3*3 {
		t.Errorf("截断后 %d 字节，valid=%v", len(got), utf8.ValidString(got))
	}
	if truncateUTF8("short", stderrMaxBytes) != "short" {
		t.Error("短字符串不应改变")
	}
}
