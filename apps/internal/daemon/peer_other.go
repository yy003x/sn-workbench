//go:build unix && !darwin && !linux

package daemon

import "errors"

func peerPID(int) (int, error) {
	return 0, errors.New("当前系统无法确认 Unix socket 对端进程号，已保留服务记录")
}
