-- sn-workbench 的初始数据库结构（执行计划 §7）。
-- 迁移在同一个事务里执行，最后由程序设置 PRAGMA user_version=1。
-- 时间一律是 UTC 的 RFC 3339 文本（毫秒定长，便于按字符串排序）。

CREATE TABLE sessions (
  id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, workspace TEXT NOT NULL, mode TEXT NOT NULL,
  model TEXT, effort TEXT, title TEXT, acp_session_id TEXT, status TEXT NOT NULL,
  last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, closed_at TEXT
);
CREATE INDEX sessions_updated ON sessions(updated_at DESC);

CREATE TABLE turns (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), idx INTEGER NOT NULL,
  prompt TEXT NOT NULL, status TEXT NOT NULL, stop_reason TEXT, result_text TEXT,
  error_json TEXT, usage_json TEXT, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
  UNIQUE(session_id, idx)
);
CREATE INDEX turns_status ON turns(status);

CREATE TABLE events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL REFERENCES sessions(id),
  turn_id TEXT, type TEXT NOT NULL, data_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX events_session_seq ON events(session_id, seq);

CREATE TABLE permissions (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
  turn_id TEXT NOT NULL REFERENCES turns(id), tool_call_json TEXT NOT NULL, options_json TEXT NOT NULL,
  status TEXT NOT NULL,            -- pending | resolved | expired
  decision_option_id TEXT, decided_by TEXT,   -- policy | user | timeout | shutdown
  created_at TEXT NOT NULL, expires_at TEXT, decided_at TEXT
);
CREATE INDEX permissions_pending ON permissions(status, session_id);

CREATE TABLE agent_probes (
  agent_id TEXT PRIMARY KEY, probed_at TEXT NOT NULL, available INTEGER NOT NULL,
  unavailable_reason TEXT, capabilities_json TEXT, config_options_json TEXT, modes_json TEXT, error TEXT
);

CREATE TABLE processes (
  session_id TEXT PRIMARY KEY REFERENCES sessions(id), pid INTEGER NOT NULL, pgid INTEGER NOT NULL,
  started_at TEXT NOT NULL, command TEXT NOT NULL
);
