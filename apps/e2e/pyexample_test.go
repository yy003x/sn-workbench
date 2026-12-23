//go:build e2e

package e2e

import (
	"net/http"
	"os"
	"path/filepath"
	"testing"

	"sn-workbench/apps/internal/apitypes"
)

// Python 执行器：通过 HTTP 用 pyexample 完成 echo、edit-in（ask 下允许）和取消。
func TestPyExample(t *testing.T) {
	t.Parallel()
	s := newServer(t, serverOptions{})
	s.start()

	var echo apitypes.TurnResult
	s.call(request{via: viaUnix, method: "POST", path: "/api/sessions?wait=1", body: s.sessionBody("pyexample", "", "hello python")}, http.StatusOK, &echo)
	if echo.Turn.Status != apitypes.TurnSucceeded || deref(echo.Turn.ResultText) != "hello python" || deref(echo.Turn.StopReason) != "end_turn" {
		t.Errorf("echo：%+v", echo.Turn)
	}

	var edit apitypes.TurnResult
	s.call(request{via: viaUnix, method: "POST", path: "/api/sessions?wait=1", body: s.sessionBody("pyexample", "ask", "scenario:edit-in")}, http.StatusOK, &edit)
	if edit.Turn.Status != apitypes.TurnAwaitingApproval || len(edit.PendingPermissions) != 1 {
		t.Fatalf("edit-in 应停在等待审批：%+v", edit)
	}
	p := edit.PendingPermissions[0]
	s.call(request{via: viaUnix, method: "POST", path: "/api/sessions/" + edit.Session.ID + "/permissions/" + p.ID,
		body: map[string]any{"optionId": optionOfKind(t, p, "allow_once")}}, http.StatusOK, nil)
	file := filepath.Join(s.ws, "example.txt")
	turn := s.waitFinished(viaUnix, edit.Session.ID, edit.Turn.ID)
	if turn.Status != apitypes.TurnSucceeded || deref(turn.ResultText) != "wrote "+file {
		t.Errorf("edit-in：%+v", turn)
	}
	if data, err := os.ReadFile(file); err != nil || string(data) != "written by snw-example-agent\n" {
		t.Errorf("%s 的内容 = %q, %v", file, data, err)
	}

	// 取消：slow 运行中取消。
	var slow apitypes.TurnResult
	s.call(request{via: viaUnix, method: "POST", path: "/api/sessions", body: s.sessionBody("pyexample", "", "scenario:slow")}, http.StatusAccepted, &slow)
	s.waitStatus(viaUnix, slow.Session.ID, slow.Turn.ID, apitypes.TurnRunning)
	var canceled apitypes.CancelResult
	s.call(request{via: viaUnix, method: "POST", path: "/api/sessions/" + slow.Session.ID + "/cancel"}, http.StatusOK, &canceled)
	if turn := s.turn(viaUnix, slow.Session.ID, slow.Turn.ID); len(canceled.CanceledTurns) != 1 || turn.Status != apitypes.TurnCanceled {
		t.Errorf("取消：%v %+v", canceled.CanceledTurns, turn)
	}
}
