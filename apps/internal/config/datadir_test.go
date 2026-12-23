package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func perm(t *testing.T, path string) os.FileMode {
	t.Helper()
	fi, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	return fi.Mode().Perm()
}

func TestEnsureDataDirCreatesParentsWith0700(t *testing.T) {
	home := realDir(t)
	data := filepath.Join(home, ".sn", "workbench")
	warns, err := EnsureDataDir(data)
	if err != nil {
		t.Fatal(err)
	}
	if len(warns) != 0 {
		t.Errorf("新建时不应有警告：%v", warns)
	}
	for _, p := range []string{filepath.Join(home, ".sn"), data, filepath.Join(data, "logs"), filepath.Join(data, "logs", "sessions"), filepath.Join(data, "probe-workspace")} {
		if got := perm(t, p); got != 0o700 {
			t.Errorf("%s 的权限是 %#o，应为 0700", p, got)
		}
	}
}

func TestEnsureDataDirKeepsExistingParentPerm(t *testing.T) {
	home := realDir(t)
	parent := filepath.Join(home, ".sn")
	if err := os.Mkdir(parent, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(parent, 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := EnsureDataDir(filepath.Join(parent, "workbench")); err != nil {
		t.Fatal(err)
	}
	if got := perm(t, parent); got != 0o755 {
		t.Errorf("已存在的上级目录权限被改成了 %#o", got)
	}
}

func TestEnsureDataDirTightensOpenPerm(t *testing.T) {
	data := filepath.Join(realDir(t), "wb")
	if err := os.Mkdir(data, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(data, 0o755); err != nil {
		t.Fatal(err)
	}
	warns, err := EnsureDataDir(data)
	if err != nil {
		t.Fatal(err)
	}
	if len(warns) != 1 || !strings.Contains(warns[0], "收紧") {
		t.Errorf("应警告权限已收紧，得到 %v", warns)
	}
	if got := perm(t, data); got != 0o700 {
		t.Errorf("权限应收紧为 0700，得到 %#o", got)
	}
}

func TestEnsureToken(t *testing.T) {
	dir := realDir(t)
	path := filepath.Join(dir, "token")
	tok, err := EnsureToken(path)
	if err != nil {
		t.Fatal(err)
	}
	if len(tok) != 64 || !isHex(tok) {
		t.Errorf("token %q 应为 64 位十六进制", tok)
	}
	if got := perm(t, path); got != 0o600 {
		t.Errorf("token 权限 %#o，应为 0600", got)
	}
	again, err := EnsureToken(path)
	if err != nil || again != tok {
		t.Errorf("再次读取应得到同一个 token：%q %v", again, err)
	}
	if err := os.Chmod(path, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := ReadToken(path); err != nil {
		t.Fatal(err)
	}
	if got := perm(t, path); got != 0o600 {
		t.Errorf("过宽的 token 权限应被收紧，得到 %#o", got)
	}
	if err := os.WriteFile(path, []byte("not-a-token"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := EnsureToken(path); err == nil {
		t.Error("内容无效的 token 文件应报错，而不是悄悄覆盖")
	}
}

func TestEndpointAndPIDFiles(t *testing.T) {
	dir := realDir(t)
	p := NewPaths(dir)
	ep := Endpoint{Unix: p.DefaultSocket, TCP: "127.0.0.1:8790", PID: 4242, Version: "dev", StartedAt: "2026-12-23T00:00:00.000Z"}
	if err := WriteEndpoint(p.Endpoint, ep); err != nil {
		t.Fatal(err)
	}
	if got := perm(t, p.Endpoint); got != 0o600 {
		t.Errorf("endpoint.json 权限 %#o", got)
	}
	got, err := ReadEndpoint(p.Endpoint)
	if err != nil || *got != ep {
		t.Fatalf("ReadEndpoint = %+v, %v", got, err)
	}
	if err := RemoveIfPID(p.Endpoint, 1); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(p.Endpoint); err != nil {
		t.Error("进程号不符时不应删除 endpoint.json")
	}
	if err := RemoveIfPID(p.Endpoint, 4242); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(p.Endpoint); !os.IsNotExist(err) {
		t.Error("进程号相符时应删除 endpoint.json")
	}

	if err := WritePID(p.PID, 777); err != nil {
		t.Fatal(err)
	}
	if pid, err := ReadPID(p.PID); err != nil || pid != 777 {
		t.Fatalf("ReadPID = %d, %v", pid, err)
	}
	if err := RemoveIfPID(p.PID, 777); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(p.PID); !os.IsNotExist(err) {
		t.Error("server.pid 应被删除")
	}
}

func TestRotateLog(t *testing.T) {
	dir := realDir(t)
	path := filepath.Join(dir, "server.log")
	if rotated, err := RotateLog(path, 10); err != nil || rotated {
		t.Fatalf("不存在的日志不轮转：%v %v", rotated, err)
	}
	if err := os.WriteFile(path, []byte("12345"), 0o600); err != nil {
		t.Fatal(err)
	}
	if rotated, _ := RotateLog(path, 10); rotated {
		t.Error("未超过阈值不应轮转")
	}
	if err := os.WriteFile(path, []byte(strings.Repeat("x", 11)), 0o600); err != nil {
		t.Fatal(err)
	}
	if rotated, err := RotateLog(path, 10); err != nil || !rotated {
		t.Fatalf("超过阈值应轮转：%v %v", rotated, err)
	}
	if _, err := os.Stat(path + ".1"); err != nil {
		t.Error("旧文件应改名为 server.log.1")
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Error("轮转后原文件应不存在，由下次写入重新创建")
	}
}

func TestSessionStderrLog(t *testing.T) {
	p := NewPaths("/d")
	if got, err := p.SessionStderrLog("ses_ABC"); err != nil || got != "/d/logs/sessions/ses_ABC.stderr.log" {
		t.Errorf("SessionStderrLog = %q, %v", got, err)
	}
	for _, bad := range []string{"", "..", "a/b"} {
		if _, err := p.SessionStderrLog(bad); err == nil {
			t.Errorf("%q 应被拒绝", bad)
		}
	}
}
