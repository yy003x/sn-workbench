//go:build unix

package daemon

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os/exec"
	"runtime"
	"time"

	"sn-workbench/apps/internal/apitypes"
)

// Open 确认服务在运行（不在运行就先 start，提示写到 stderr），通过 socket 拿到登录网址。
// printURL 为 true 时只把网址打印到 stdout；否则同时打开浏览器。
func Open(env Env, printURL bool) int {
	st := Probe(env)
	if !st.Running {
		if code := start(env, env.Stderr); code != ExitOK {
			return code
		}
		st = Probe(env)
		if !st.Running {
			fmt.Fprintln(env.Stderr, "sn-workbench: 服务启动后无法连接")
			return ExitError
		}
	}
	code, err := requestAuthCode(st.Socket)
	if err != nil {
		fmt.Fprintf(env.Stderr, "sn-workbench: 获取登录网址失败：%v\n", err)
		return ExitError
	}
	fmt.Fprintln(env.Stdout, code.URL)
	if printURL {
		return ExitOK
	}
	opener := env.OpenBrowser
	if opener == nil {
		opener = openBrowser
	}
	if err := opener(code.URL); err != nil {
		fmt.Fprintf(env.Stderr, "sn-workbench: 无法打开浏览器（%v），请手动打开上面的网址（60 秒内有效）\n", err)
	}
	return ExitOK
}

func requestAuthCode(socket string) (*apitypes.AuthCode, error) {
	client := UnixClient(socket, 10*time.Second)
	defer client.CloseIdleConnections()
	resp, err := client.Post("http://local/api/auth/code", "application/json", nil)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	if resp.StatusCode != http.StatusOK {
		var p apitypes.Problem
		if json.Unmarshal(body, &p) == nil && p.Detail != "" {
			return nil, fmt.Errorf("%s（%s）", p.Detail, p.Code)
		}
		return nil, fmt.Errorf("服务返回 %d", resp.StatusCode)
	}
	var code apitypes.AuthCode
	if err := json.Unmarshal(body, &code); err != nil {
		return nil, err
	}
	return &code, nil
}

func openBrowser(url string) error {
	name := "xdg-open"
	if runtime.GOOS == "darwin" {
		name = "open"
	}
	path, err := exec.LookPath(name)
	if err != nil {
		return fmt.Errorf("找不到 %s", name)
	}
	cmd := exec.Command(path, url)
	if err := cmd.Start(); err != nil {
		return err
	}
	go cmd.Wait()
	return nil
}
