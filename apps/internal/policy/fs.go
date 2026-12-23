package policy

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
)

// MaxReadBytes 是 fs/read_text_file 一次最多读取的文件大小。
const MaxReadBytes = 8 << 20

// fs 规则的错误。调用方据此回复执行器（拒绝类错误不含文件内容）。
var (
	// ErrReadOnly 表示 read-only 档位下不允许写文件。
	ErrReadOnly = errors.New("read-only 档位不允许写文件")
	// ErrNotFound 表示要读的文件不存在。
	ErrNotFound = errors.New("文件不存在")
	// ErrIsDir 表示目标是目录。
	ErrIsDir = errors.New("目标是目录")
	// ErrTooLarge 表示文件超过 MaxReadBytes。
	ErrTooLarge = errors.New("文件太大")
)

// IsDenied 报告 err 是否是规则拒绝（而不是读写本身出错）。
func IsDenied(err error) bool {
	return errors.Is(err, ErrOutside) || errors.Is(err, ErrReadOnly)
}

// WriteTextFile 按 fs/write_text_file 的规则写文件：
//   - read-only 档位一律拒绝；
//   - 目标路径必须在工作区内（已存在部分先解析符号链接）；
//   - 先写同目录下的临时文件再 rename，保留原文件的权限位（新文件为 0644）；
//   - 父目录不存在时创建，只会创建在工作区内。
func WriteTextFile(tier, workspace, path, content string) error {
	switch tier {
	case TierWorkspaceWrite, TierAsk, TierFullAccess:
	case TierReadOnly:
		return ErrReadOnly
	default:
		return fmt.Errorf("未知的权限档 %q：%w", tier, ErrReadOnly)
	}
	target, err := ResolveInside(workspace, path)
	if err != nil {
		return err
	}
	ws, err := filepath.EvalSymlinks(filepath.Clean(workspace))
	if err != nil || target == ws {
		return ErrIsDir
	}
	perm := fs.FileMode(0o644)
	if fi, err := os.Stat(target); err == nil {
		if fi.IsDir() {
			return ErrIsDir
		}
		perm = fi.Mode().Perm()
	} else if !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	dir := filepath.Dir(target)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return err
	}
	// 创建父目录之后再确认一次：父目录必须仍然在工作区内。
	if _, err := ResolveInside(ws, dir); err != nil {
		return err
	}
	tmp, err := os.CreateTemp(dir, "."+filepath.Base(target)+".snw-*")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	defer os.Remove(tmpName) // rename 成功后这里删不到任何东西
	if _, err := io.WriteString(tmp, content); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Chmod(perm); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmpName, target)
}

// ReadTextFile 按 fs/read_text_file 的规则读文件：目标路径必须在工作区内。
// line 是起始行（从 1 开始），limit 是最多读取的行数；为 0 表示不限。
func ReadTextFile(workspace, path string, line, limit int) (string, error) {
	target, err := ResolveInside(workspace, path)
	if err != nil {
		return "", err
	}
	f, err := os.Open(target)
	if errors.Is(err, fs.ErrNotExist) {
		return "", ErrNotFound
	}
	if err != nil {
		return "", err
	}
	defer f.Close()
	fi, err := f.Stat()
	if err != nil {
		return "", err
	}
	if fi.IsDir() {
		return "", ErrIsDir
	}
	data, err := io.ReadAll(io.LimitReader(f, MaxReadBytes+1))
	if err != nil {
		return "", err
	}
	if len(data) > MaxReadBytes {
		return "", ErrTooLarge
	}
	return string(sliceLines(data, line, limit)), nil
}

// sliceLines 取出从第 line 行（从 1 开始）起的 limit 行，保留行尾的换行符。
func sliceLines(data []byte, line, limit int) []byte {
	if line <= 1 && limit <= 0 {
		return data
	}
	start := 0
	for n := 1; n < line; n++ {
		i := bytes.IndexByte(data[start:], '\n')
		if i < 0 {
			return nil
		}
		start += i + 1
	}
	if limit <= 0 {
		return data[start:]
	}
	end := start
	for n := 0; n < limit; n++ {
		i := bytes.IndexByte(data[end:], '\n')
		if i < 0 {
			return data[start:]
		}
		end += i + 1
	}
	return data[start:end]
}
