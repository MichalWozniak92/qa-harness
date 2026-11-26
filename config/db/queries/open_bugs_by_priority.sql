-- name: open_bugs_by_priority
-- description: Open issues of the enrichment issue types grouped by priority.
-- params: issue_types (JSON array, default from profile enrich_issue_types)
SELECT COALESCE(priority, 'None') AS priority, COUNT(*) AS open_issues
FROM jira_issues
WHERE status_category != 'Done'
  AND issue_type IN (SELECT value FROM json_each(:issue_types))
GROUP BY COALESCE(priority, 'None')
ORDER BY open_issues DESC;
