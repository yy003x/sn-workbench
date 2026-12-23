package httpapi

import (
	"context"
	"net/http"

	"github.com/danielgtaylor/huma/v2"

	"sn-workbench/apps/internal/apitypes"
)

type agentPath struct {
	ID string `path:"id" doc:"执行器 id"`
}

type agentListOutput struct{ Body apitypes.AgentList }

type agentOutput struct{ Body apitypes.Agent }

func (s *Server) registerAgents() {
	register(s, huma.Operation{
		OperationID: "listAgents",
		Method:      http.MethodGet,
		Path:        "/api/agents",
		Summary:     "执行器列表",
		Description: "按注册表顺序。available 是实时检查命令和 requires 的结果；capabilities、config_options 和 native_modes " +
			"来自最近一次能力探测（服务启动后在后台探测一次）。",
		Tags:   []string{"agents"},
		Errors: []int{http.StatusUnauthorized, http.StatusServiceUnavailable},
	}, s.listAgents)

	register(s, huma.Operation{
		OperationID: "probeAgent",
		Method:      http.MethodPost,
		Path:        "/api/agents/{id}/probe",
		Summary:     "探测执行器",
		Description: "同步探测（最多 60 秒）：在 probe-workspace 下执行 initialize 和 session/new，读取能力、配置项和原生模式。" +
			"同一个执行器的探测串行执行，正在探测时等它的结果。探测失败时 probe_error 给出原因。",
		Tags:   []string{"agents"},
		Errors: []int{http.StatusUnauthorized, http.StatusNotFound, http.StatusServiceUnavailable},
	}, s.probeAgent)
}

func (s *Server) listAgents(ctx context.Context, _ *struct{}) (*agentListOutput, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	list, err := m.Catalog().List(ctx)
	if err != nil {
		return nil, err
	}
	return &agentListOutput{Body: apitypes.AgentList{Agents: list}}, nil
}

func (s *Server) probeAgent(ctx context.Context, in *agentPath) (*agentOutput, error) {
	m, err := s.manager()
	if err != nil {
		return nil, err
	}
	cat := m.Catalog()
	spec, ok := cat.Spec(in.ID)
	if !ok {
		return nil, apitypes.Problemf(http.StatusNotFound, apitypes.CodeNotFound, "执行器不存在：%s", in.ID)
	}
	info, err := cat.Probe(ctx, in.ID)
	if err != nil {
		return nil, err
	}
	return &agentOutput{Body: cat.ViewProbe(spec, info)}, nil
}
