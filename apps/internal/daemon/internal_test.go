//go:build unix

package daemon

import "testing"

func TestLooksLikeServe(t *testing.T) {
	cases := map[string]bool{
		"/usr/local/bin/sn-workbench --data-dir /tmp/d serve":            true,
		"/x/sn-workbench --data-dir /tmp/d --config /c.yaml serve":       true,
		"/x/sn-workbench --data-dir=/tmp/d serve --no-tcp":               true,
		"./bin/sn-workbench serve":                                       true,
		"/x/sn-workbench --data-dir /tmp/other serve":                    false,
		"/x/sn-workbench --data-dir /tmp/d start":                        false,
		"/usr/bin/sleep 60":                                              false,
		"node /x/sn-workbench serve":                                     false,
		"/x/sn-workbench --data-dir /tmp/d/sub serve":                    false,
		"/x/sn-workbench-dev --data-dir /tmp/d serve":                    true,
		"/x/sn-workbench --data-dir /tmp/d tui serve-like-arg --no-wait": false,
	}
	for command, want := range cases {
		if got := looksLikeServe(command, "/tmp/d"); got != want {
			t.Errorf("looksLikeServe(%q) = %v", command, got)
		}
	}
}

func TestSameAddr(t *testing.T) {
	cases := map[[2]string]bool{
		{"127.0.0.1:8790", "127.0.0.1:8790"}: true,
		{"localhost:8790", "127.0.0.1:8790"}: true,
		{"127.0.0.1:0", "127.0.0.1:51234"}:   true,
		{"127.0.0.1:8790", "127.0.0.1:8791"}: false,
		{"[::1]:8790", "[::1]:8790"}:         true,
		{"bad", "127.0.0.1:1"}:               false,
	}
	for c, want := range cases {
		if got := sameAddr(c[0], c[1]); got != want {
			t.Errorf("sameAddr(%q, %q) = %v", c[0], c[1], got)
		}
	}
}

func TestVersionLess(t *testing.T) {
	min := [3]int{22, 19, 0}
	for v, want := range map[[3]int]bool{{22, 18, 9}: true, {22, 19, 0}: false, {23, 0, 0}: false, {20, 99, 99}: true, {26, 12, 1}: false} {
		if versionLess(v, min) != want {
			t.Errorf("versionLess(%v) = %v", v, !want)
		}
	}
}
