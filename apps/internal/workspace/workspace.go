// Package workspace 校验工作区路径并列出目录。
//
// 工作区必须位于 workspace_roots 之一内。判断前先解析符号链接，再用 filepath.Rel 判断：
// 结果为「..」或以「../」开头就是越界。
package workspace

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
)

var (
	// ErrNotAllowed 表示路径（解析符号链接后）不在任何允许的根目录内。
	ErrNotAllowed = errors.New("路径不在允许的工作区根目录内")
	// ErrNotFound 表示路径不存在。
	ErrNotFound = errors.New("路径不存在")
	// ErrNotDir 表示路径不是目录。
	ErrNotDir = errors.New("路径不是目录")
	// ErrNotAbs 表示路径不是绝对路径。
	ErrNotAbs = errors.New("路径必须是绝对路径")
)

// Roots 是允许的工作区根目录（已解析符号链接的绝对路径）。
type Roots struct {
	roots []string
	home  string
}

// NewRoots 解析每个根目录的符号链接；根目录必须存在。home 用来展开 ~。
func NewRoots(roots []string, home string) (*Roots, error) {
	if len(roots) == 0 {
		return nil, errors.New("至少需要一个工作区根目录")
	}
	r := &Roots{home: home}
	for _, root := range roots {
		real, err := filepath.EvalSymlinks(expandHome(root, home))
		if err != nil {
			return nil, fmt.Errorf("工作区根目录 %s 无法解析：%w", root, err)
		}
		real, err = filepath.Abs(real)
		if err != nil {
			return nil, err
		}
		if !slices.Contains(r.roots, real) {
			r.roots = append(r.roots, real)
		}
	}
	return r, nil
}

// List 返回根目录列表（副本）。
func (r *Roots) List() []string { return slices.Clone(r.roots) }

// Within 判断已经是绝对、干净路径的 p 是否在 root 内（含 root 本身）。
// 「..foo」这样以两个点开头的普通名字不算越界。
func Within(root, p string) bool {
	rel, err := filepath.Rel(root, p)
	if err != nil {
		return false
	}
	return rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator))
}

// Contains 判断已解析符号链接的绝对路径是否在某个根目录内。
func (r *Roots) Contains(real string) bool {
	for _, root := range r.roots {
		if Within(root, real) {
			return true
		}
	}
	return false
}

// RootOf 返回包含 real 的根目录（多个时取最长的）；不在任何根目录内时返回空字符串。
func (r *Roots) RootOf(real string) string {
	best := ""
	for _, root := range r.roots {
		if Within(root, real) && len(root) > len(best) {
			best = root
		}
	}
	return best
}

// Resolve 把用户给的工作区路径解析为真实的绝对路径，并检查它是允许范围内的已存在目录。
// 支持 ~ 开头的路径。
func (r *Roots) Resolve(p string) (string, error) {
	p = expandHome(strings.TrimSpace(p), r.home)
	if p == "" || !filepath.IsAbs(p) {
		return "", ErrNotAbs
	}
	real, err := filepath.EvalSymlinks(filepath.Clean(p))
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return "", ErrNotFound
		}
		return "", err
	}
	if !r.Contains(real) {
		return "", ErrNotAllowed
	}
	fi, err := os.Stat(real)
	if err != nil {
		return "", err
	}
	if !fi.IsDir() {
		return "", ErrNotDir
	}
	return real, nil
}

// ResolvePath 解析可能还不存在的路径：最长的已存在前缀按符号链接解析，剩下的部分原样拼上。
// 策略判断「写入目标是否在工作区内」时用它，避免通过符号链接跳出工作区。
func ResolvePath(p string) (string, error) {
	if !filepath.IsAbs(p) {
		return "", ErrNotAbs
	}
	p = filepath.Clean(p)
	var rest []string
	cur := p
	for {
		real, err := filepath.EvalSymlinks(cur)
		if err == nil {
			slices.Reverse(rest)
			return filepath.Join(append([]string{real}, rest...)...), nil
		}
		if !errors.Is(err, fs.ErrNotExist) {
			return "", err
		}
		parent := filepath.Dir(cur)
		if parent == cur {
			return p, nil
		}
		rest = append(rest, filepath.Base(cur))
		cur = parent
	}
}

// Entry 是目录列表里的一项。
type Entry struct {
	Name  string
	Path  string
	IsGit bool
}

// Listing 是一个目录下的子目录列表。
type Listing struct {
	Path string
	// Parent 是上一级目录；已经是根目录时为空。
	Parent  string
	Entries []Entry
}

// ListDirs 列出 p 下的子目录（不含文件），按名字排序。p 为空时取第一个根目录。
// hidden 为 false 时跳过以「.」开头的目录。指向根目录之外的符号链接不列出。
func (r *Roots) ListDirs(p string, hidden bool) (Listing, error) {
	if strings.TrimSpace(p) == "" {
		p = r.roots[0]
	}
	dir, err := r.Resolve(p)
	if err != nil {
		return Listing{}, err
	}
	des, err := os.ReadDir(dir)
	if err != nil {
		return Listing{}, err
	}
	out := Listing{Path: dir, Entries: []Entry{}}
	if !slices.Contains(r.roots, dir) {
		if parent := filepath.Dir(dir); r.Contains(parent) {
			out.Parent = parent
		}
	}
	for _, de := range des {
		name := de.Name()
		if !hidden && strings.HasPrefix(name, ".") {
			continue
		}
		full := filepath.Join(dir, name)
		switch {
		case de.IsDir():
		case de.Type()&fs.ModeSymlink != 0:
			real, err := filepath.EvalSymlinks(full)
			if err != nil || !r.Contains(real) {
				continue
			}
			fi, err := os.Stat(real)
			if err != nil || !fi.IsDir() {
				continue
			}
		default:
			continue
		}
		out.Entries = append(out.Entries, Entry{Name: name, Path: full, IsGit: isGit(full)})
	}
	slices.SortFunc(out.Entries, func(a, b Entry) int { return strings.Compare(a.Name, b.Name) })
	return out, nil
}

// isGit 判断目录下是否有 .git（目录或文件，后者是 worktree / submodule）。
func isGit(dir string) bool {
	_, err := os.Lstat(filepath.Join(dir, ".git"))
	return err == nil
}

func expandHome(p, home string) string {
	if home == "" {
		return p
	}
	if p == "~" {
		return home
	}
	if strings.HasPrefix(p, "~/") {
		return filepath.Join(home, p[2:])
	}
	return p
}
