-- processes 表也记录能力探测启动的执行器进程：服务在探测中途被强行杀掉时，下次启动按同样的条件清理它们。
--   - 会话的执行器进程：session_id 是会话 id（每个会话最多一行），probe_agent 为 NULL；
--   - 探测进程：session_id 为 NULL，probe_agent 是执行器 id，探测结束后删除。
-- id 是行号，清理和删除探测记录都按它定位。

CREATE TABLE processes_new (
  id INTEGER PRIMARY KEY,
  session_id TEXT UNIQUE REFERENCES sessions(id),
  probe_agent TEXT,
  pid INTEGER NOT NULL, pgid INTEGER NOT NULL, started_at TEXT NOT NULL, command TEXT NOT NULL,
  CHECK ((session_id IS NULL) <> (probe_agent IS NULL))
);
INSERT INTO processes_new (session_id, pid, pgid, started_at, command)
  SELECT session_id, pid, pgid, started_at, command FROM processes;
DROP TABLE processes;
ALTER TABLE processes_new RENAME TO processes;
