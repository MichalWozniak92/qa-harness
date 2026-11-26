-- QA harness project database, baseline schema (version 1). Brief section 7.
-- Only listed fields are stored. Comments of tickets are not stored (only their count).
-- Later changes go to migrations/db/NNNN_<name>.sql; qa_db.py applies them by PRAGMA user_version.

CREATE TABLE jira_issues (
  key TEXT PRIMARY KEY,
  issue_type TEXT NOT NULL,
  status TEXT NOT NULL,
  status_category TEXT,
  priority TEXT,
  reporter TEXT,
  assignee TEXT,
  components TEXT NOT NULL DEFAULT '[]',      -- JSON array
  labels TEXT NOT NULL DEFAULT '[]',          -- JSON array
  versions TEXT NOT NULL DEFAULT '[]',        -- JSON array (fix versions)
  sprint TEXT,
  parent_key TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  resolved_at TEXT,
  title TEXT NOT NULL,
  description_md TEXT,                        -- ADF converted to Markdown, sanitized
  environment TEXT,
  comment_count INTEGER NOT NULL DEFAULT 0,
  content_hash TEXT NOT NULL
);
CREATE INDEX jira_issues_type_status ON jira_issues(issue_type, status_category);
CREATE INDEX jira_issues_updated ON jira_issues(updated_at);

CREATE TABLE jira_links (
  key TEXT NOT NULL,
  linked_key TEXT NOT NULL,
  link_type TEXT NOT NULL,
  PRIMARY KEY (key, linked_key, link_type)
);

CREATE TABLE enrichment (
  key TEXT PRIMARY KEY REFERENCES jira_issues(key) ON DELETE CASCADE,
  summary TEXT NOT NULL,
  repro_steps TEXT NOT NULL DEFAULT '[]',     -- JSON array; empty when the description has no steps
  area TEXT NOT NULL,                         -- from config/areas.json or 'unknown'
  symptom TEXT NOT NULL,                      -- crash, ui, data, network, performance, other
  platforms TEXT NOT NULL DEFAULT '[]',       -- JSON array
  confidence INTEGER NOT NULL CHECK (confidence BETWEEN 0 AND 10),
  model TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  enriched_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE issues_fts USING fts5(key UNINDEXED, title, summary, steps);

CREATE TRIGGER jira_issues_ai AFTER INSERT ON jira_issues BEGIN
  INSERT INTO issues_fts(key, title, summary, steps) VALUES (new.key, new.title, '', '');
END;
CREATE TRIGGER jira_issues_au AFTER UPDATE OF title ON jira_issues BEGIN
  UPDATE issues_fts SET title = new.title WHERE key = new.key;
END;
CREATE TRIGGER jira_issues_ad AFTER DELETE ON jira_issues BEGIN
  DELETE FROM issues_fts WHERE key = old.key;
END;
CREATE TRIGGER enrichment_ai AFTER INSERT ON enrichment BEGIN
  UPDATE issues_fts SET summary = new.summary, steps = new.repro_steps WHERE key = new.key;
END;
CREATE TRIGGER enrichment_au AFTER UPDATE ON enrichment BEGIN
  UPDATE issues_fts SET summary = new.summary, steps = new.repro_steps WHERE key = new.key;
END;

CREATE TABLE testcases (
  id TEXT PRIMARY KEY,                        -- local ID L-<hash>
  suite TEXT NOT NULL,
  title TEXT NOT NULL,
  priority TEXT,
  labels TEXT NOT NULL DEFAULT '[]',
  platforms TEXT NOT NULL DEFAULT '[]',
  automation_status TEXT NOT NULL DEFAULT 'none',
  basis TEXT                                  -- requirement ID, risk ID, spec section or heuristic
);

CREATE TABLE executions (
  case_id TEXT NOT NULL,
  executed_at TEXT NOT NULL,
  build TEXT NOT NULL,
  platform TEXT NOT NULL,
  executed_by TEXT NOT NULL,
  status TEXT NOT NULL,
  run_id TEXT NOT NULL,
  steps_hash TEXT NOT NULL,
  verified INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (case_id, run_id, platform)
);

CREATE TABLE run_results (
  case_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  issue TEXT,
  platform TEXT NOT NULL,
  status TEXT NOT NULL,
  executed_by TEXT NOT NULL,
  classification TEXT NOT NULL,
  data_mode TEXT NOT NULL,
  build TEXT,
  recorded_at TEXT NOT NULL,
  PRIMARY KEY (case_id, run_id, platform)
);

CREATE TABLE defect_links (
  jira_key TEXT NOT NULL,
  case_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  platform TEXT NOT NULL,
  build TEXT,
  linked_at TEXT NOT NULL,
  evidence_path TEXT,
  PRIMARY KEY (jira_key, case_id, run_id, platform)
);

CREATE TABLE sync_state (
  source TEXT PRIMARY KEY,                    -- e.g. jira:<PROJECT>
  cursor TEXT,
  synced_at TEXT NOT NULL,
  records INTEGER NOT NULL DEFAULT 0,
  errors TEXT
);
