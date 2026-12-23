// Package webui 提供网页的静态文件。
//
// 用 -tags webembed 构建时（make build），clients/web/dist 被复制到本目录的 dist/ 并嵌入可执行文件；
// 没有这个标签时，所有页面都返回「网页未构建」的提示，go build 和 go test 不依赖网页的构建产物。
package webui

import (
	"io/fs"
	"net/http"
	"path"
	"strings"
)

// Embedded 报告网页是否已嵌入。
func Embedded() bool { return files() != nil }

// Handler 返回单页应用的处理器：存在的文件直接返回；路径最后一段带扩展名但文件不存在时返回 404；
// 其他路径一律返回 index.html，由前端路由处理。只处理 GET 和 HEAD，调用方负责过滤方法和 /api 路径。
func Handler() http.Handler { return handlerFor(files()) }

func handlerFor(root fs.FS) http.Handler {
	if root == nil {
		return http.HandlerFunc(notBuilt)
	}
	return &spa{root: root, files: http.FileServerFS(root)}
}

type spa struct {
	root  fs.FS
	files http.Handler
}

func (s *spa) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	name := strings.TrimPrefix(path.Clean("/"+r.URL.Path), "/")
	if name != "" && name != "index.html" {
		if fi, err := fs.Stat(s.root, name); err == nil && !fi.IsDir() {
			if strings.HasPrefix(name, "assets/") {
				// 构建产物的文件名带内容哈希，可以长期缓存。
				w.Header().Set("Cache-Control", "public, max-age=31536000, immutable")
			} else {
				w.Header().Set("Cache-Control", "no-cache")
			}
			s.files.ServeHTTP(w, r)
			return
		}
		if path.Ext(name) != "" {
			http.NotFound(w, r)
			return
		}
	}
	s.serveIndex(w, r)
}

func (s *spa) serveIndex(w http.ResponseWriter, r *http.Request) {
	data, err := fs.ReadFile(s.root, "index.html")
	if err != nil {
		notBuilt(w, r)
		return
	}
	h := w.Header()
	h.Set("Content-Type", "text/html; charset=utf-8")
	h.Set("Cache-Control", "no-cache")
	h.Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(http.StatusOK)
	if r.Method != http.MethodHead {
		w.Write(data)
	}
}

// NotBuiltPage 是没有嵌入网页时返回的页面。
const NotBuiltPage = `<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>sn-workbench</title></head>
<body>
<h1>网页未构建</h1>
<p>网页未构建，先运行 make build。</p>
<p>服务的 HTTP API 不受影响，可以继续使用。</p>
</body>
</html>
`

func notBuilt(w http.ResponseWriter, r *http.Request) {
	h := w.Header()
	h.Set("Content-Type", "text/html; charset=utf-8")
	h.Set("Cache-Control", "no-store")
	h.Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(http.StatusOK)
	if r.Method != http.MethodHead {
		w.Write([]byte(NotBuiltPage))
	}
}
