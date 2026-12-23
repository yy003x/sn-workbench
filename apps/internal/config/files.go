package config

import (
	"bytes"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// TokenBytes 是 token 的随机字节数；文件里存十六进制，共 64 个字符。
const TokenBytes = 32

// ServerLogMaxBytes 是 server.log 的轮转阈值。
const ServerLogMaxBytes = 10 << 20

// EnsureToken 读取 token 文件；不存在时生成 32 字节随机数，以十六进制写入，权限 0600。
// 已有文件的权限比 0600 宽时收紧。
func EnsureToken(path string) (string, error) {
	for range 2 {
		tok, err := ReadToken(path)
		if err == nil {
			return tok, nil
		}
		if !errors.Is(err, fs.ErrNotExist) {
			return "", err
		}
		buf := make([]byte, TokenBytes)
		if _, err := rand.Read(buf); err != nil {
			return "", err
		}
		tok = hex.EncodeToString(buf)
		f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, FilePerm)
		if errors.Is(err, fs.ErrExist) {
			continue // 另一个进程刚刚创建了它，重新读取。
		}
		if err != nil {
			return "", fmt.Errorf("创建 token 文件失败：%w", err)
		}
		_, werr := f.WriteString(tok + "\n")
		cerr := f.Close()
		if err := errors.Join(werr, cerr); err != nil {
			os.Remove(path)
			return "", fmt.Errorf("写入 token 文件失败：%w", err)
		}
		return tok, nil
	}
	return ReadToken(path)
}

// ReadToken 读取并校验 token 文件；权限比 0600 宽时收紧。
func ReadToken(path string) (string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	tok := strings.TrimSpace(string(data))
	if len(tok) != 2*TokenBytes || !isHex(tok) {
		return "", fmt.Errorf("token 文件 %s 的内容无效：删除它，服务下次启动时会重新生成", path)
	}
	if fi, err := os.Stat(path); err == nil && fi.Mode().Perm()&0o077 != 0 {
		if err := os.Chmod(path, FilePerm); err != nil {
			return "", fmt.Errorf("收紧 token 文件的权限失败：%w", err)
		}
	}
	return tok, nil
}

func isHex(s string) bool {
	for _, r := range s {
		if !strings.ContainsRune("0123456789abcdefABCDEF", r) {
			return false
		}
	}
	return true
}

// Endpoint 是 endpoint.json 的内容：客户端靠它找到正在运行的服务。
type Endpoint struct {
	// Unix 是 Unix socket 的绝对路径。
	Unix string `json:"unix"`
	// TCP 是实际的 TCP 监听地址（host:port）；没开 TCP 时为空字符串。
	TCP string `json:"tcp"`
	// PID 是 serve 进程的进程号。
	PID int `json:"pid"`
	// Version 是服务的版本。
	Version string `json:"version"`
	// StartedAt 是启动时间（UTC，RFC 3339）。
	StartedAt string `json:"started_at"`
}

// WriteEndpoint 以 0600 原子写入 endpoint.json。
func WriteEndpoint(path string, ep Endpoint) error {
	data, err := json.MarshalIndent(ep, "", "  ")
	if err != nil {
		return err
	}
	return WriteFileAtomic(path, append(data, '\n'), FilePerm)
}

// ReadEndpoint 读取 endpoint.json。
func ReadEndpoint(path string) (*Endpoint, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var ep Endpoint
	if err := json.Unmarshal(data, &ep); err != nil {
		return nil, fmt.Errorf("endpoint.json 无效：%w", err)
	}
	return &ep, nil
}

// WritePID 以 0600 写入进程号文件。
func WritePID(path string, pid int) error {
	return WriteFileAtomic(path, []byte(strconv.Itoa(pid)+"\n"), FilePerm)
}

// ReadPID 读取进程号文件。
func ReadPID(path string) (int, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return 0, err
	}
	pid, err := strconv.Atoi(strings.TrimSpace(string(data)))
	if err != nil || pid <= 0 {
		return 0, fmt.Errorf("进程号文件 %s 的内容无效", path)
	}
	return pid, nil
}

// RemoveIfPID 在文件记录的进程号等于 pid 时删除 path；用于退出时只清理自己写的文件。
// path 可以是 server.pid 或 endpoint.json。
func RemoveIfPID(path string, pid int) error {
	data, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	var got int
	if bytes.HasPrefix(bytes.TrimSpace(data), []byte("{")) {
		var ep Endpoint
		if json.Unmarshal(data, &ep) == nil {
			got = ep.PID
		}
	} else {
		got, _ = strconv.Atoi(strings.TrimSpace(string(data)))
	}
	if got != pid {
		return nil
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	return nil
}

// RotateLog 在 path 超过 maxBytes 时把它改名为 path.1（覆盖旧的 .1）。
func RotateLog(path string, maxBytes int64) (rotated bool, err error) {
	fi, err := os.Stat(path)
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	if fi.Size() <= maxBytes {
		return false, nil
	}
	if err := os.Rename(path, path+".1"); err != nil {
		return false, err
	}
	return true, nil
}

// OpenLogFile 以追加方式打开日志文件，不存在时以 0600 创建。
func OpenLogFile(path string) (*os.File, error) {
	return os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_APPEND, FilePerm)
}

// WriteFileAtomic 先写同目录下的临时文件再改名，保证读者看不到写了一半的内容。
func WriteFileAtomic(path string, data []byte, perm fs.FileMode) error {
	f, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".tmp-*")
	if err != nil {
		return err
	}
	tmp := f.Name()
	ok := false
	defer func() {
		if !ok {
			os.Remove(tmp)
		}
	}()
	if err := f.Chmod(perm); err != nil {
		f.Close()
		return err
	}
	if _, err := f.Write(data); err != nil {
		f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		return err
	}
	ok = true
	return nil
}
