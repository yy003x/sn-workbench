//go:build unix

package app

import (
	"context"
	"fmt"

	"sn-workbench/apps/internal/agents"
	"sn-workbench/apps/internal/session"
)

// WireSessions 接上执行器目录和会话管理器（serve 的 Setup）：加载注册表，修复上次运行留下的状态并把排队的轮次
// 重新入队，接到 HTTP API 上，在后台探测全部执行器；退出时由会话管理器中断轮次、关闭执行器进程。
func WireSessions(a *App) error {
	reg, err := agents.Load(a.Config)
	if err != nil {
		return err
	}
	cat := agents.NewCatalog(agents.CatalogOptions{
		Config:   a.Config,
		Registry: reg,
		Store:    a.Store,
		Paths:    a.Paths,
		Version:  a.Version,
		Logger:   a.Logger.With("component", "agents"),
		Environ:  a.environ,
	})
	m := session.New(session.Options{
		Config:  a.Config,
		Store:   a.Store,
		Bus:     a.Bus,
		Catalog: cat,
		Roots:   a.Roots,
		Paths:   a.Paths,
		Version: a.Version,
		Logger:  a.Logger.With("component", "session"),
	})
	if err := m.Recover(context.Background()); err != nil {
		m.Shutdown(context.Background())
		return fmt.Errorf("恢复会话状态失败：%w", err)
	}
	a.Sessions = m
	a.HTTP.AttachSessions(m)
	a.OnShutdown(m.Shutdown)
	cat.ProbeAllInBackground()
	return nil
}
