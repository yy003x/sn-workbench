//go:build unix

package daemon

import (
	"os"
	"syscall"
	"testing"

	"sn-workbench/apps/internal/config"
)

func TestStopPreservesUnverifiedEndpoint(t *testing.T) {
	dir := t.TempDir()
	f, err := os.Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		t.Fatal(err)
	}
	paths := config.NewPaths(dir)
	if err := config.WritePID(paths.PID, os.Getpid()); err != nil {
		t.Fatal(err)
	}
	if err := config.WriteEndpoint(paths.Endpoint, config.Endpoint{PID: os.Getpid(), Unix: paths.DefaultSocket}); err != nil {
		t.Fatal(err)
	}
	if code := Stop(Env{DataDir: dir, Stdout: os.Stdout, Stderr: os.Stderr}); code != ExitError {
		t.Fatalf("stop = %d", code)
	}
	if _, err := config.ReadPID(paths.PID); err != nil {
		t.Error(err)
	}
	if _, err := config.ReadEndpoint(paths.Endpoint); err != nil {
		t.Error(err)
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
