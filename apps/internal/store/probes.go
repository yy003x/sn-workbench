package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"time"
)

// AgentProbe 是 agent_probes 表的一行：某个执行器最近一次能力探测的结果。
type AgentProbe struct {
	AgentID           string
	ProbedAt          time.Time
	Available         bool
	UnavailableReason string
	CapabilitiesJSON  json.RawMessage
	ConfigOptionsJSON json.RawMessage
	ModesJSON         json.RawMessage
	Error             string
}

const probeColumns = `agent_id, probed_at, available, unavailable_reason, capabilities_json, config_options_json,
	modes_json, error`

func scanProbe(s scanner) (AgentProbe, error) {
	var (
		out                          AgentProbe
		probedAt                     string
		available                    int
		reason, caps, opts, modes, e sql.NullString
	)
	if err := s.Scan(&out.AgentID, &probedAt, &available, &reason, &caps, &opts, &modes, &e); err != nil {
		return AgentProbe{}, err
	}
	out.Available = available != 0
	out.UnavailableReason, out.Error = reason.String, e.String
	for _, f := range []struct {
		dst *json.RawMessage
		src sql.NullString
	}{{&out.CapabilitiesJSON, caps}, {&out.ConfigOptionsJSON, opts}, {&out.ModesJSON, modes}} {
		if f.src.Valid {
			*f.dst = json.RawMessage(f.src.String)
		}
	}
	t, err := ParseTime(probedAt)
	out.ProbedAt = t
	return out, err
}

// GetAgentProbe 读取某个执行器的探测结果；没有探测过时返回 ErrNotFound。
func (r Reader) GetAgentProbe(ctx context.Context, agentID string) (AgentProbe, error) {
	row := r.q.QueryRowContext(ctx, `SELECT `+probeColumns+` FROM agent_probes WHERE agent_id = ?`, agentID)
	p, err := scanProbe(row)
	return p, notFound(err)
}

// ListAgentProbes 返回全部探测结果，按 agent_id 排序。
func (r Reader) ListAgentProbes(ctx context.Context) ([]AgentProbe, error) {
	rows, err := r.q.QueryContext(ctx, `SELECT `+probeColumns+` FROM agent_probes ORDER BY agent_id`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []AgentProbe{}
	for rows.Next() {
		p, err := scanProbe(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, p)
	}
	return out, rows.Err()
}

// UpsertAgentProbe 写入（或覆盖）某个执行器的探测结果。
func (t *Tx) UpsertAgentProbe(ctx context.Context, p AgentProbe) error {
	available := 0
	if p.Available {
		available = 1
	}
	_, err := t.tx.ExecContext(ctx, `INSERT INTO agent_probes (`+probeColumns+`) VALUES (?,?,?,?,?,?,?,?)
		ON CONFLICT(agent_id) DO UPDATE SET probed_at = excluded.probed_at, available = excluded.available,
		unavailable_reason = excluded.unavailable_reason, capabilities_json = excluded.capabilities_json,
		config_options_json = excluded.config_options_json, modes_json = excluded.modes_json, error = excluded.error`,
		p.AgentID, FormatTime(p.ProbedAt), available, nullString(p.UnavailableReason), nullJSON(p.CapabilitiesJSON),
		nullJSON(p.ConfigOptionsJSON), nullJSON(p.ModesJSON), nullString(p.Error))
	return err
}
