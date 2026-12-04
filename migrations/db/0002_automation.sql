-- Build step 6: automation runs (runner rows of the ledger, rule 50) and Jira project versions (escaped defects).
CREATE TABLE IF NOT EXISTS automation_runs (
  case_id TEXT NOT NULL,
  executed_at TEXT NOT NULL,
  build TEXT NOT NULL,
  platform TEXT NOT NULL,
  status TEXT NOT NULL,
  flaky INTEGER NOT NULL DEFAULT 0,
  suite TEXT,
  target TEXT,
  flow TEXT,
  run_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS automation_runs_case ON automation_runs(case_id, executed_at);

CREATE TABLE IF NOT EXISTS jira_versions (
  name TEXT PRIMARY KEY,
  release_date TEXT,                          -- YYYY-MM-DD from Jira, NULL when not set
  released INTEGER NOT NULL DEFAULT 0,
  archived INTEGER NOT NULL DEFAULT 0
);
