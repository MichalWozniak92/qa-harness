-- name: bugs_by_area
-- description: Open issues of the enrichment issue types grouped by enriched area and priority ('unenriched' when enrichment is missing).
-- params: issue_types (JSON array, default from profile enrich_issue_types)
SELECT COALESCE(e.area, 'unenriched') AS area, COALESCE(i.priority, 'None') AS priority, COUNT(*) AS open_issues
FROM jira_issues AS i
LEFT JOIN enrichment AS e ON e.key = i.key
WHERE i.status_category != 'Done'
  AND i.issue_type IN (SELECT value FROM json_each(:issue_types))
GROUP BY 1, 2
ORDER BY open_issues DESC;
