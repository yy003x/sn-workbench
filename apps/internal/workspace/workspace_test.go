package workspace

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
)

// layout 创建：
//
//	<tmp>/root/proj/.git/        git 仓库
//	<tmp>/root/proj/src/
//	<tmp>/root/.hidden/
//	<tmp>/root/..foo/            以两个点开头的普通目录
//	<tmp>/root/file.txt
//	<tmp>/root/link-in  -> root/proj
//	<tmp>/root/link-out -> outside
//	<tmp>/outside/
//	<tmp>/root-sibling/          名字以根目录为前缀的兄弟目录
func layout(t *testing.T) (tmp string, roots *Roots) {
	t.Helper()
	tmp, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	for _, d := range []string{"root/proj/.git", "root/proj/src", "root/.hidden", "root/..foo", "outside", "root-sibling"} {
		if err := os.MkdirAll(filepath.Join(tmp, d), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	os.WriteFile(filepath.Join(tmp, "root/file.txt"), []byte("x"), 0o644)
	os.Symlink(filepath.Join(tmp, "root/proj"), filepath.Join(tmp, "root/link-in"))
	os.Symlink(filepath.Join(tmp, "outside"), filepath.Join(tmp, "root/link-out"))
	roots, err = NewRoots([]string{filepath.Join(tmp, "root")}, tmp)
	if err != nil {
		t.Fatal(err)
	}
	return tmp, roots
}

func TestResolve(t *testing.T) {
	tmp, roots := layout(t)
	ok := map[string]string{
		"root":              "root",
		"root/proj":         "root/proj",
		"root/proj/src/../": "root/proj",
		"root/link-in":      "root/proj",
		"root/..foo":        "root/..foo",
	}
	for in, want := range ok {
		got, err := roots.Resolve(filepath.Join(tmp, in))
		if err != nil || got != filepath.Join(tmp, want) {
			t.Errorf("Resolve(%s) = %s, %v；应为 %s", in, got, err, want)
		}
	}
	if got, err := roots.Resolve("~/root/proj"); err != nil || got != filepath.Join(tmp, "root/proj") {
		t.Errorf("~ 应展开为 home：%s %v", got, err)
	}
	bad := map[string]error{
		filepath.Join(tmp, "root/link-out"):     ErrNotAllowed, // 符号链接越界
		filepath.Join(tmp, "outside"):           ErrNotAllowed, // 根目录之外
		filepath.Join(tmp, "root/../outside"):   ErrNotAllowed, // .. 越界
		filepath.Join(tmp, "root-sibling"):      ErrNotAllowed, // 前缀相同的兄弟目录
		filepath.Join(tmp, "root/missing"):      ErrNotFound,
		filepath.Join(tmp, "root/file.txt"):     ErrNotDir,
		"root/proj":                             ErrNotAbs,
		"":                                      ErrNotAbs,
		filepath.Join(tmp, "root/link-out/sub"): ErrNotFound,
	}
	for in, want := range bad {
		if _, err := roots.Resolve(in); !errors.Is(err, want) {
			t.Errorf("Resolve(%q) = %v，应为 %v", in, err, want)
		}
	}
}

func TestSymlinkedRootIsResolved(t *testing.T) {
	tmp, _ := layout(t)
	os.Symlink(filepath.Join(tmp, "root"), filepath.Join(tmp, "root-link"))
	roots, err := NewRoots([]string{filepath.Join(tmp, "root-link"), filepath.Join(tmp, "root")}, "")
	if err != nil {
		t.Fatal(err)
	}
	if got := roots.List(); len(got) != 1 || got[0] != filepath.Join(tmp, "root") {
		t.Errorf("根目录应解析并去重：%v", got)
	}
	if got, err := roots.Resolve(filepath.Join(tmp, "root-link/proj")); err != nil || got != filepath.Join(tmp, "root/proj") {
		t.Errorf("通过符号链接根目录访问：%s %v", got, err)
	}
	if _, err := NewRoots([]string{filepath.Join(tmp, "nope")}, ""); err == nil {
		t.Error("不存在的根目录应报错")
	}
}

func TestWithin(t *testing.T) {
	cases := map[[2]string]bool{
		{"/a/b", "/a/b"}:       true,
		{"/a/b", "/a/b/c"}:     true,
		{"/a/b", "/a/b/..c"}:   true,
		{"/a/b", "/a/bc"}:      false,
		{"/a/b", "/a"}:         false,
		{"/a/b", "/a/c/../b"}:  true, // Rel 会清理路径
		{"/a/b", "/x/y"}:       false,
		{"/", "/anything/at"}:  true,
		{"/a/b", "/a/b/../.."}: false,
	}
	for c, want := range cases {
		if got := Within(c[0], c[1]); got != want {
			t.Errorf("Within(%q, %q) = %v", c[0], c[1], got)
		}
	}
}

func TestResolvePath(t *testing.T) {
	tmp, roots := layout(t)
	got, err := ResolvePath(filepath.Join(tmp, "root/link-out/new/file.txt"))
	if err != nil || got != filepath.Join(tmp, "outside/new/file.txt") {
		t.Errorf("ResolvePath = %s, %v", got, err)
	}
	if roots.Contains(got) {
		t.Error("经符号链接指向根目录之外的写入目标应判为越界")
	}
	got, _ = ResolvePath(filepath.Join(tmp, "root/link-in/new.txt"))
	if got != filepath.Join(tmp, "root/proj/new.txt") || !roots.Contains(got) {
		t.Errorf("ResolvePath(link-in) = %s", got)
	}
	if _, err := ResolvePath("relative"); !errors.Is(err, ErrNotAbs) {
		t.Errorf("相对路径应报 ErrNotAbs：%v", err)
	}
	if roots.RootOf(filepath.Join(tmp, "root/proj")) != filepath.Join(tmp, "root") || roots.RootOf(filepath.Join(tmp, "outside")) != "" {
		t.Error("RootOf 不对")
	}
}

func TestListDirs(t *testing.T) {
	tmp, roots := layout(t)
	l, err := roots.ListDirs(filepath.Join(tmp, "root"), false)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, e := range l.Entries {
		names = append(names, e.Name)
		if e.Name == "proj" && (!e.IsGit || e.Path != filepath.Join(tmp, "root/proj")) {
			t.Errorf("proj 应标记为 git 仓库：%+v", e)
		}
		if e.Name == "link-in" && !e.IsGit {
			t.Errorf("指向仓库的符号链接也应标记 is_git：%+v", e)
		}
	}
	// ..foo 以「.」开头，hidden=false 时也跳过；file.txt 不是目录；link-out 越界。
	if got := len(names); got != 2 || names[0] != "link-in" || names[1] != "proj" {
		t.Errorf("列表 = %v", names)
	}
	if l.Parent != "" || l.Path != filepath.Join(tmp, "root") {
		t.Errorf("根目录不应有上一级：%+v", l)
	}

	l, _ = roots.ListDirs(filepath.Join(tmp, "root"), true)
	if len(l.Entries) != 4 {
		t.Errorf("hidden=true 应包含 .hidden 和 ..foo：%+v", l.Entries)
	}

	l, _ = roots.ListDirs(filepath.Join(tmp, "root/proj"), false)
	if l.Parent != filepath.Join(tmp, "root") || len(l.Entries) != 1 || l.Entries[0].Name != "src" || l.Entries[0].IsGit {
		t.Errorf("proj 的列表 = %+v", l)
	}

	l, _ = roots.ListDirs("", false)
	if l.Path != filepath.Join(tmp, "root") || len(l.Entries) != 2 || l.Parent != "" {
		t.Errorf("空路径应取第一个根目录：%+v", l)
	}

	if _, err := roots.ListDirs(filepath.Join(tmp, "outside"), false); !errors.Is(err, ErrNotAllowed) {
		t.Errorf("根目录之外应报 ErrNotAllowed：%v", err)
	}
	if _, err := roots.ListDirs(filepath.Join(tmp, "root/link-out"), false); !errors.Is(err, ErrNotAllowed) {
		t.Errorf("越界的符号链接应报 ErrNotAllowed：%v", err)
	}
}
