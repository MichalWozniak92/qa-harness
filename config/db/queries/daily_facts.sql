-- name: daily_facts
-- description: Database facts for the daily summary (rule 42) in the window: issues of the enrichment types created and resolved by priority, defects linked to runs, final results recorded by status, and the tester's issues in a retest status (tester account cached from Jira /myself by retest_queue.py).
-- params: since, until (ISO timestamps, default the daily window: from the previous working day 00:00 local to the end of today), issue_types (JSON array, default from profile enrich_issue_types), statuses (JSON array, default from profile retest_statuses)
WITH win AS (
  SELECT datetime(:since) AS since, datetime(:until) AS until
),
issues AS (
  SELECT COALESCE(priority, 'None') AS priority, issue_type, status, reporter,
         datetime(CASE WHEN created_at GLOB '*[+-][0-9][0-9][0-9][0-9]'
                       THEN substr(created_at, 1, length(created_at) - 2) || ':' || substr(created_at, -2)
                       ELSE created_at END) AS created,
         datetime(CASE WHEN resolved_at GLOB '*[+-][0-9][0-9][0-9][0-9]'
                       THEN substr(resolved_at, 1, length(resolved_at) - 2) || ':' || substr(resolved_at, -2)
                       ELSE resolved_at END) AS resolved
  FROM jira_issues
),
tester AS (
  SELECT cursor AS account FROM sync_state WHERE source LIKE 'jira-myself:%' ORDER BY synced_at DESC LIMIT 1
)
SELECT 'defects_created' AS fact, i.priority AS priority, COUNT(*) AS issues
FROM issues AS i, win
WHERE i.issue_type IN (SELECT value FROM json_each(:issue_types)) AND i.created >= win.since AND i.created < win.until
GROUP BY i.priority
UNION ALL
SELECT 'defects_resolved', i.priority, COUNT(*)
FROM issues AS i, win
WHERE i.issue_type IN (SELECT value FROM json_each(:issue_types)) AND i.resolved >= win.since AND i.resolved < win.until
GROUP BY i.priority
UNION ALL
SELECT 'retest_waiting', i.priority, COUNT(*)
FROM issues AS i
WHERE i.reporter = (SELECT account FROM tester) AND i.status IN (SELECT value FROM json_each(:statuses))
GROUP BY i.priority
UNION ALL
SELECT 'defects_linked', 'All', COUNT(DISTINCT d.jira_key)
FROM defect_links AS d, win
WHERE datetime(d.linked_at) >= win.since AND datetime(d.linked_at) < win.until
HAVING COUNT(*) > 0
UNION ALL
SELECT 'results_recorded', r.status, COUNT(*)
FROM run_results AS r, win
WHERE datetime(r.recorded_at) >= win.since AND datetime(r.recorded_at) < win.until
GROUP BY r.status
ORDER BY 1, 2;
