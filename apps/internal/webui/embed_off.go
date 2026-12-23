//go:build !webembed

package webui

import "io/fs"

// 没有 webembed 标签时不嵌入网页，页面返回「网页未构建，先运行 make build」。
func files() fs.FS { return nil }
