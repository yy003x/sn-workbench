package daemon

import "syscall"

func peerPID(fd int) (int, error) {
	// Darwin 的 <sys/un.h>，标准库 syscall 没有导出这两个常量。
	const solLocal, localPeerPID = 0, 2
	return syscall.GetsockoptInt(fd, solLocal, localPeerPID)
}
