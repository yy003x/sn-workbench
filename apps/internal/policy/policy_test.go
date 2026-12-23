package policy

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
)

// workspaceWithEscape 创建工作区：里面有一个文件 in.txt、一个子目录 sub，
// 以及指向工作区外目录的符号链接 escape 和指向工作区内文件的符号链接 link.txt。
func workspaceWithEscape(t *testing.T) (ws, outside string) {
	t.Helper()
	base, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	ws = filepath.Join(base, "ws")
	outside = filepath.Join(base, "outside")
	for _, d := range []string{filepath.Join(ws, "sub"), outside} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(ws, "in.txt"), []byte("in\n"), 0o640); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(ws, "escape")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(ws, "in.txt"), filepath.Join(ws, "link.txt")); err != nil {
		t.Fatal(err)
	}
	return ws, outside
}

func TestPolicyWithin(t *testing.T) {
	ws, outside := workspaceWithEscape(t)
	cases := map[string]bool{
		ws:                                     true,
		filepath.Join(ws, "in.txt"):            true,
		filepath.Join(ws, "new", "deep.txt"):   true,  // 不存在的部分不解析
		filepath.Join(ws, "link.txt"):          true,  // 指向工作区内
		ws + "/sub/../x":                       false, // 含 .. 段一律算在外面
		ws + "/escape/../x":                    false, // 词法上在内，实际经符号链接落在工作区外
		filepath.Join(ws, "escape", "x.txt"):   false, // 经符号链接逃出
		filepath.Join(ws, "escape"):            false,
		filepath.Join(ws, "..", "outside"):     false,
		filepath.Join(outside, "x.txt"):        false,
		filepath.Dir(ws):                       false,
		ws + "-sibling/x":                      false, // 前缀相同但不是子目录
		"relative/path.txt":                    false,
		"":                                     false,
		filepath.Join(ws, "in.txt", "notadir"): false, // 经过文件，无法解析
	}
	for p, want := range cases {
		if got := Within(ws, p); got != want {
			t.Errorf("Within(%q) = %v，应为 %v", p, got, want)
		}
	}
	if Within("relative", filepath.Join(ws, "in.txt")) {
		t.Error("工作区是相对路径时应一律不在内")
	}
}

// TestDecideTable 覆盖全部 kind × 档位 × 路径情况（执行计划 §9）。
func TestPolicyDecideTable(t *testing.T) {
	ws, outside := workspaceWithEscape(t)
	paths := map[string][]string{
		"inside":  {filepath.Join(ws, "in.txt"), filepath.Join(ws, "new.txt")},
		"outside": {filepath.Join(ws, "in.txt"), filepath.Join(outside, "x.txt")},
		"escape":  {filepath.Join(ws, "escape", "x.txt")},
		"none":    nil,
	}
	tiers := []string{TierReadOnly, TierWorkspaceWrite, TierAsk, TierFullAccess}
	// want 按 tiers 的顺序给出决定。
	type row struct {
		kinds []string
		path  string
		fetch bool
		want  [4]Decision
	}
	rows := []row{
		{kinds: []string{KindRead, KindSearch, KindThink}, path: "inside", want: [4]Decision{Allow, Allow, Allow, Allow}},
		{kinds: []string{KindRead, KindSearch, KindThink}, path: "outside", want: [4]Decision{Allow, Allow, Allow, Allow}},
		{kinds: []string{KindRead, KindSearch, KindThink}, path: "none", want: [4]Decision{Allow, Allow, Allow, Allow}},
		{kinds: []string{KindFetch}, path: "none", want: [4]Decision{Reject, Reject, Ask, Allow}},
		{kinds: []string{KindFetch}, path: "none", fetch: true, want: [4]Decision{Allow, Allow, Ask, Allow}},
		{kinds: []string{KindEdit, KindDelete, KindMove}, path: "inside", want: [4]Decision{Reject, Allow, Ask, Allow}},
		{kinds: []string{KindEdit, KindDelete, KindMove}, path: "outside", want: [4]Decision{Reject, Reject, Reject, Allow}},
		{kinds: []string{KindEdit, KindDelete, KindMove}, path: "escape", want: [4]Decision{Reject, Reject, Reject, Allow}},
		{kinds: []string{KindEdit, KindDelete, KindMove}, path: "none", want: [4]Decision{Reject, Reject, Reject, Allow}},
		{kinds: []string{KindExecute, KindSwitchMode, KindOther, "", "teleport"}, path: "inside", want: [4]Decision{Reject, Reject, Ask, Allow}},
		{kinds: []string{KindExecute, KindSwitchMode, KindOther, "", "teleport"}, path: "none", want: [4]Decision{Reject, Reject, Ask, Allow}},
		{kinds: []string{KindExecute, KindSwitchMode, KindOther}, path: "outside", fetch: true, want: [4]Decision{Reject, Reject, Ask, Allow}},
	}
	for _, r := range rows {
		for _, kind := range r.kinds {
			for i, tier := range tiers {
				got := Decide(Request{Tier: tier, Kind: kind, Locations: paths[r.path], Workspace: ws, AllowFetch: r.fetch})
				if got != r.want[i] {
					t.Errorf("Decide(%s, %q, %s, allow_fetch=%v) = %s，应为 %s", tier, kind, r.path, r.fetch, got, r.want[i])
				}
			}
		}
	}
	for _, kind := range Kinds {
		if got := Decide(Request{Tier: "root", Kind: kind, Locations: paths["inside"], Workspace: ws}); got != Reject {
			t.Errorf("未知档位下 %s 应拒绝，得到 %s", kind, got)
		}
	}
}

func TestPolicyNormalizeKind(t *testing.T) {
	for _, k := range Kinds {
		if NormalizeKind(k) != k {
			t.Errorf("NormalizeKind(%q) 改变了已知 kind", k)
		}
	}
	for _, k := range []string{"", "Edit", "shell", "read "} {
		if NormalizeKind(k) != KindOther {
			t.Errorf("NormalizeKind(%q) 应为 other", k)
		}
	}
}

func TestPolicyPickOption(t *testing.T) {
	opts := []Option{
		{ID: "always", Kind: OptionAllowAlways},
		{ID: "once", Kind: OptionAllowOnce},
		{ID: "once-2", Kind: OptionAllowOnce},
		{ID: "never", Kind: OptionRejectAlways},
		{ID: "no", Kind: OptionRejectOnce},
	}
	if id, ok := PickOption(opts, true); !ok || id != "once" {
		t.Errorf("允许时选 %q %v，应为第一个 allow_once", id, ok)
	}
	if id, ok := PickOption(opts, false); !ok || id != "no" {
		t.Errorf("拒绝时选 %q %v，应为 reject_once", id, ok)
	}
	alwaysOnly := []Option{{ID: "always", Kind: OptionAllowAlways}, {ID: "never", Kind: OptionRejectAlways}}
	for _, allow := range []bool{true, false} {
		if id, ok := PickOption(alwaysOnly, allow); ok {
			t.Errorf("只有 always 类选项时不应选出 %q（应回复 cancelled）", id)
		}
	}
}

func TestPolicyWriteTextFile(t *testing.T) {
	ws, outside := workspaceWithEscape(t)
	// read-only 一律拒绝，未知档位也拒绝。
	for _, tier := range []string{TierReadOnly, "bogus"} {
		err := WriteTextFile(tier, ws, filepath.Join(ws, "a.txt"), "x")
		if !errors.Is(err, ErrReadOnly) || !IsDenied(err) {
			t.Errorf("%s 下写文件 = %v，应被拒绝", tier, err)
		}
	}
	if _, err := os.Stat(filepath.Join(ws, "a.txt")); !errors.Is(err, os.ErrNotExist) {
		t.Error("被拒绝的写入不应创建文件")
	}
	// 越界和符号链接逃逸。
	for _, p := range []string{filepath.Join(outside, "x.txt"), filepath.Join(ws, "escape", "x.txt"), "rel.txt"} {
		if err := WriteTextFile(TierFullAccess, ws, p, "x"); !errors.Is(err, ErrOutside) {
			t.Errorf("写 %s = %v，应为 ErrOutside", p, err)
		}
	}
	if entries, _ := os.ReadDir(outside); len(entries) != 0 {
		t.Errorf("工作区外出现了文件：%v", entries)
	}
	// 保留权限位，覆盖原内容。
	in := filepath.Join(ws, "in.txt")
	if err := WriteTextFile(TierWorkspaceWrite, ws, in, "new\n"); err != nil {
		t.Fatal(err)
	}
	fi, err := os.Stat(in)
	if err != nil || fi.Mode().Perm() != 0o640 {
		t.Errorf("权限位 = %v %v，应保留 0640", fi.Mode().Perm(), err)
	}
	if b, _ := os.ReadFile(in); string(b) != "new\n" {
		t.Errorf("内容 = %q", b)
	}
	// 经工作区内的符号链接写入，改的是链接指向的文件，链接本身保留。
	if err := WriteTextFile(TierAsk, ws, filepath.Join(ws, "link.txt"), "via link\n"); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(in); string(b) != "via link\n" {
		t.Errorf("经链接写入后 in.txt = %q", b)
	}
	if fi, err := os.Lstat(filepath.Join(ws, "link.txt")); err != nil || fi.Mode()&os.ModeSymlink == 0 {
		t.Error("符号链接应保留")
	}
	// 新文件 0644，并创建工作区内的父目录。
	deep := filepath.Join(ws, "a", "b", "c.txt")
	if err := WriteTextFile(TierWorkspaceWrite, ws, deep, "deep"); err != nil {
		t.Fatal(err)
	}
	if fi, err := os.Stat(deep); err != nil || fi.Mode().Perm() != 0o644 {
		t.Errorf("新文件 = %v %v", fi, err)
	}
	// 目标是目录或工作区本身。
	for _, p := range []string{filepath.Join(ws, "sub"), ws} {
		if err := WriteTextFile(TierWorkspaceWrite, ws, p, "x"); !errors.Is(err, ErrIsDir) {
			t.Errorf("写目录 %s = %v，应为 ErrIsDir", p, err)
		}
	}
	// 不留下临时文件。
	entries, _ := os.ReadDir(ws)
	for _, e := range entries {
		if len(e.Name()) > 0 && e.Name()[0] == '.' {
			t.Errorf("留下了临时文件 %s", e.Name())
		}
	}
}

func TestPolicyReadTextFile(t *testing.T) {
	ws, outside := workspaceWithEscape(t)
	if err := os.WriteFile(filepath.Join(ws, "lines.txt"), []byte("1\n2\n3\n4\n5"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(outside, "secret.txt"), []byte("secret"), 0o644); err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		line, limit int
		want        string
	}{
		{0, 0, "1\n2\n3\n4\n5"},
		{1, 0, "1\n2\n3\n4\n5"},
		{2, 2, "2\n3\n"},
		{4, 10, "4\n5"},
		{0, 1, "1\n"},
		{9, 1, ""},
	}
	for _, c := range cases {
		got, err := ReadTextFile(ws, filepath.Join(ws, "lines.txt"), c.line, c.limit)
		if err != nil || got != c.want {
			t.Errorf("line=%d limit=%d：%q %v，应为 %q", c.line, c.limit, got, err, c.want)
		}
	}
	for _, p := range []string{filepath.Join(outside, "secret.txt"), filepath.Join(ws, "escape", "secret.txt")} {
		if got, err := ReadTextFile(ws, p, 0, 0); !errors.Is(err, ErrOutside) || got != "" {
			t.Errorf("读 %s = %q %v，应为 ErrOutside", p, got, err)
		}
	}
	if _, err := ReadTextFile(ws, filepath.Join(ws, "missing.txt"), 0, 0); !errors.Is(err, ErrNotFound) {
		t.Errorf("读不存在的文件 = %v", err)
	}
	if _, err := ReadTextFile(ws, filepath.Join(ws, "sub"), 0, 0); !errors.Is(err, ErrIsDir) {
		t.Errorf("读目录 = %v", err)
	}
	if got, err := ReadTextFile(ws, filepath.Join(ws, "link.txt"), 0, 0); err != nil || got != "in\n" {
		t.Errorf("经工作区内的链接读 = %q %v", got, err)
	}
}
