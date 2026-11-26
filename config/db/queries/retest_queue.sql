-- name: retest_queue
-- description: Issues reported by the tester that are in a status ready for QA (profile retest_statuses).
-- params: reporter, statuses (JSON array, default from profile retest_statuses)
SELECT i.key, i.status, i.priority, i.title
FROM jira_issues AS i
WHERE i.reporter = :reporter
  AND i.status IN (SELECT value FROM json_each(:statuses))
ORDER BY i.updated_at DESC;
