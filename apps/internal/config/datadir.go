package config

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
)

// 数据目录的权限。
const (
	DirPerm  fs.FileMode = 0o700
	FilePerm fs.FileMode = 0o600
)

// ResolveDataDir 按 --data-dir、SN_WORKBENCH_HOME、~/.sn/workbench 的顺序确定数据目录，返回绝对路径。
// 它只计算路径，不创建目录。
func ResolveDataDir(flagValue string, getenv func(string) string, home string) (string, error) {
	if getenv == nil {
		getenv = os.Getenv
	}
	value, from := flagValue, "--data-dir"
	if value == "" {
		value, from = getenv(EnvHome), EnvHome
	}
	if value == "" {
		if home == "" {
			h, err := os.UserHomeDir()
			if err != nil || h == "" {
				return "", fmt.Errorf("无法确定用户主目录，请用 --data-dir 或 %s 指定数据目录", EnvHome)
			}
			home = h
		}
		return filepath.Join(home, ".sn", "workbench"), nil
	}
	if home == "" {
		home, _ = os.UserHomeDir()
	}
	p, err := filepath.Abs(ExpandHome(value, home))
	if err != nil {
		return "", fmt.Errorf("%s：%w", from, err)
	}
	return p, nil
}

// Paths 是数据目录里各个文件的位置。
type Paths struct {
	DataDir        string
	DB             string
	DefaultSocket  string
	Token          string
	Endpoint       string
	PID            string
	ConfigFile     string
	LogsDir        string
	ServerLog      string
	SessionLogsDir string
	ProbeWorkspace string
}

// NewPaths 返回 dataDir 下各文件的路径。
func NewPaths(dataDir string) Paths {
	logs := filepath.Join(dataDir, "logs")
	return Paths{
		DataDir:        dataDir,
		DB:             filepath.Join(dataDir, "workbench.db"),
		DefaultSocket:  filepath.Join(dataDir, "workbench.sock"),
		Token:          filepath.Join(dataDir, "token"),
		Endpoint:       filepath.Join(dataDir, "endpoint.json"),
		PID:            filepath.Join(dataDir, "server.pid"),
		ConfigFile:     filepath.Join(dataDir, "config.yaml"),
		LogsDir:        logs,
		ServerLog:      filepath.Join(logs, "server.log"),
		SessionLogsDir: filepath.Join(logs, "sessions"),
		ProbeWorkspace: filepath.Join(dataDir, "probe-workspace"),
	}
}

// SessionStderrLog 返回某个会话的执行器 stderr 日志路径。
func (p Paths) SessionStderrLog(sessionID string) (string, error) {
	if sessionID == "" || strings.ContainsAny(sessionID, `/\`) || sessionID == "." || sessionID == ".." {
		return "", fmt.Errorf("会话 ID %q 不能用作文件名", sessionID)
	}
	return filepath.Join(p.SessionLogsDir, sessionID+".stderr.log"), nil
}

// EnsureDataDir 创建数据目录及其子目录（logs、logs/sessions、probe-workspace），权限 0700。
//
// 缺少的上级目录也以 0700 创建（例如 ~/.sn），已存在的上级目录不改权限。
// 数据目录已存在但权限比 0700 宽时收紧为 0700，并在返回的警告里说明。
func EnsureDataDir(dataDir string) (warnings []string, err error) {
	if !filepath.IsAbs(dataDir) {
		return nil, fmt.Errorf("数据目录必须是绝对路径：%q", dataDir)
	}
	fi, err := os.Stat(dataDir)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		if err := os.MkdirAll(dataDir, DirPerm); err != nil {
			return nil, fmt.Errorf("创建数据目录 %s 失败：%w", dataDir, err)
		}
		// MkdirAll 受 umask 影响，这里显式设为 0700。
		if err := os.Chmod(dataDir, DirPerm); err != nil {
			return nil, err
		}
	case err != nil:
		return nil, fmt.Errorf("数据目录 %s 不可用：%w", dataDir, err)
	case !fi.IsDir():
		return nil, fmt.Errorf("数据目录 %s 不是目录", dataDir)
	default:
		if perm := fi.Mode().Perm(); perm&0o077 != 0 {
			if err := os.Chmod(dataDir, DirPerm); err != nil {
				return nil, fmt.Errorf("收紧数据目录 %s 的权限失败：%w", dataDir, err)
			}
			warnings = append(warnings, fmt.Sprintf("数据目录 %s 的权限是 %#o，已收紧为 0700", dataDir, perm))
		}
	}
	p := NewPaths(dataDir)
	for _, dir := range []string{p.LogsDir, p.SessionLogsDir, p.ProbeWorkspace} {
		if err := os.Mkdir(dir, DirPerm); err != nil && !errors.Is(err, fs.ErrExist) {
			return warnings, fmt.Errorf("创建 %s 失败：%w", dir, err)
		}
	}
	return warnings, nil
}

// CheckDataDir 只检查数据目录的状态，不做任何修改。exists 为 false 时其余字段无意义。
func CheckDataDir(dataDir string) (exists bool, perm fs.FileMode, err error) {
	fi, err := os.Stat(dataDir)
	if errors.Is(err, fs.ErrNotExist) {
		return false, 0, nil
	}
	if err != nil {
		return false, 0, err
	}
	if !fi.IsDir() {
		return true, fi.Mode().Perm(), fmt.Errorf("%s 不是目录", dataDir)
	}
	return true, fi.Mode().Perm(), nil
}
