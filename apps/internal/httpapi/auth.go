package httpapi

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"html"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"github.com/danielgtaylor/huma/v2"

	"sn-workbench/apps/internal/apitypes"
)

const (
	// SessionCookieName 是网页登录 cookie 的名字。
	SessionCookieName = "snw_session"
	// SessionCookieMaxAge 是 cookie 的有效期（30 天）。
	SessionCookieMaxAge = 30 * 24 * 60 * 60
	// AuthCodeTTL 是一次性登录码的有效期。
	AuthCodeTTL = 60 * time.Second
	// maxAuthCodes 是同时有效的登录码上限，超过时丢弃最早的。
	maxAuthCodes = 64
)

// SessionCookieValue 返回网页 cookie 的值：hex(HMAC-SHA256(token, "web-session"))，密钥是 token 的十六进制字符串。
// token 不变，cookie 就一直有效；删除 token 文件并重启服务即可让所有网页登录失效。
func SessionCookieValue(token string) string {
	mac := hmac.New(sha256.New, []byte(token))
	mac.Write([]byte("web-session"))
	return hex.EncodeToString(mac.Sum(nil))
}

// authCodes 是一次性登录码：只在内存里，60 秒有效，用一次就作废。
type authCodes struct {
	mu    sync.Mutex
	now   func() time.Time
	codes map[string]time.Time // 登录码 → 过期时间
	order []string
}

func newAuthCodes(now func() time.Time) *authCodes {
	return &authCodes{now: now, codes: map[string]time.Time{}}
}

func (a *authCodes) issue() (string, time.Time) {
	a.mu.Lock()
	defer a.mu.Unlock()
	now := a.now()
	a.purge(now)
	for len(a.order) >= maxAuthCodes {
		delete(a.codes, a.order[0])
		a.order = a.order[1:]
	}
	code := rand.Text()
	expires := now.Add(AuthCodeTTL)
	a.codes[code] = expires
	a.order = append(a.order, code)
	return code, expires
}

// redeem 校验并作废登录码。
func (a *authCodes) redeem(code string) bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	expires, ok := a.codes[code]
	if !ok {
		return false
	}
	delete(a.codes, code)
	for i, c := range a.order {
		if c == code {
			a.order = append(a.order[:i], a.order[i+1:]...)
			break
		}
	}
	return a.now().Before(expires)
}

func (a *authCodes) purge(now time.Time) {
	kept := a.order[:0]
	for _, c := range a.order {
		if now.Before(a.codes[c]) {
			kept = append(kept, c)
		} else {
			delete(a.codes, c)
		}
	}
	a.order = kept
}

type authCodeOutput struct {
	Body apitypes.AuthCode
}

func (s *Server) registerAuth() {
	register(s, huma.Operation{
		OperationID:   "createAuthCode",
		Method:        http.MethodPost,
		Path:          "/api/auth/code",
		Summary:       "生成网页登录码",
		Description:   "只接受 Unix socket 或 Bearer token，不接受 cookie。登录码 60 秒内有效，只能用一次；url 使用实际的 TCP 监听地址。没有开 TCP 时返回 409 tcp_disabled。",
		Tags:          []string{"auth"},
		Security:      securityBearer,
		DefaultStatus: http.StatusOK,
		Errors:        []int{http.StatusUnauthorized, http.StatusConflict},
	}, s.createAuthCode)

	s.mux.HandleFunc("GET /auth", s.redeemAuthCode)
	s.api.OpenAPI().AddOperation(&huma.Operation{
		OperationID: "redeemAuthCode",
		Method:      http.MethodGet,
		Path:        "/auth",
		Summary:     "用登录码登录网页",
		Description: "登录码有效时设置 cookie（HttpOnly、SameSite=Strict、Path=/、30 天），并 302 跳转到 /；无效或过期时返回 401 和一个简短的 HTML 页面。",
		Tags:        []string{"auth"},
		Security:    securityNone,
		Parameters: []*huma.Param{{
			Name: "code", In: "query", Required: true, Description: "POST /api/auth/code 返回的登录码",
			Schema: &huma.Schema{Type: huma.TypeString},
		}},
		Responses: map[string]*huma.Response{
			"302": {
				Description: "登录成功，跳转到 /",
				Headers: map[string]*huma.Param{
					"Location":   {Schema: &huma.Schema{Type: huma.TypeString}},
					"Set-Cookie": {Schema: &huma.Schema{Type: huma.TypeString}},
				},
			},
			"401": {
				Description: "登录码无效或已过期",
				Content:     map[string]*huma.MediaType{"text/html": {Schema: &huma.Schema{Type: huma.TypeString}}},
			},
		},
	})
}

func (s *Server) createAuthCode(context.Context, *struct{}) (*authCodeOutput, error) {
	addr := s.deps.TCPAddr()
	if addr == "" {
		return nil, apitypes.NewProblem(http.StatusConflict, apitypes.CodeTCPDisabled, "服务没有开 TCP 监听（listen.tcp 为空或使用了 --no-tcp），网页无法访问")
	}
	code, expires := s.codes.issue()
	return &authCodeOutput{Body: apitypes.AuthCode{
		Code:      code,
		URL:       loginURL(addr, code),
		ExpiresAt: apitypes.Time(expires),
	}}, nil
}

// loginURL 返回登录网址。addr 是监听器的实际地址，IPv6 已经带方括号。
func loginURL(addr, code string) string {
	return "http://" + addr + "/auth?code=" + url.QueryEscape(code)
}

const authFailedPage = `<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>sn-workbench</title></head>
<body>
<h1>登录失败</h1>
<p>%s</p>
</body>
</html>
`

func (s *Server) redeemAuthCode(w http.ResponseWriter, r *http.Request) {
	h := w.Header()
	h.Set("Cache-Control", "no-store")
	h.Set("Referrer-Policy", "no-referrer")
	code := r.URL.Query().Get("code")
	if code == "" || !s.codes.redeem(code) {
		h.Set("Content-Type", "text/html; charset=utf-8")
		h.Set("X-Content-Type-Options", "nosniff")
		w.WriteHeader(http.StatusUnauthorized)
		msg := html.EscapeString("登录链接无效或已过期，请重新运行 sn-workbench open。")
		w.Write([]byte(strings.Replace(authFailedPage, "%s", msg, 1)))
		return
	}
	http.SetCookie(w, &http.Cookie{
		Name:     SessionCookieName,
		Value:    s.cookieValue,
		Path:     "/",
		MaxAge:   SessionCookieMaxAge,
		HttpOnly: true,
		SameSite: http.SameSiteStrictMode,
	})
	http.Redirect(w, r, "/", http.StatusFound)
}
