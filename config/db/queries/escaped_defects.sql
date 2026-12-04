-- name: escaped_defects
-- description: Defects reported after a release, by enriched area, with that area's coverage before the release: cases, cases executed before the release date, executions by executor and automated cases. Give release=<Jira version with a release date> or since=<YYYY-MM-DD> (brief section 12).
-- params: release (Jira version name, optional), since (YYYY-MM-DD, used when the version has no date), issue_types (JSON array, default from profile enrich_issue_types), area_suites (JSON object area -> suite, default from config/areas.json)
WITH cutoff AS (
  SELECT COALESCE((SELECT release_date FROM jira_versions WHERE name = :release AND release_date IS NOT NULL), NULLIF(:since, '')) AS day
),
escaped AS (
  SELECT COALESCE(e.area, 'unenriched') AS area, i.key
  FROM jira_issues AS i
  LEFT JOIN enrichment AS e ON e.key = i.key
  WHERE i.issue_type IN (SELECT value FROM json_each(:issue_types))
    AND (SELECT day FROM cutoff) IS NOT NULL
    AND substr(i.created_at, 1, 10) > (SELECT day FROM cutoff)
),
mapping AS (
  SELECT key AS area, LOWER(value) AS suite FROM json_each(:area_suites)
),
coverage AS (
  SELECT LOWER(t.suite) AS suite, COUNT(DISTINCT t.id) AS cases,
         COUNT(DISTINCT CASE WHEN x.case_id IS NOT NULL THEN t.id END) AS executed_cases,
         SUM(CASE WHEN x.executed_by = 'agent' THEN 1 ELSE 0 END) AS by_agent,
         SUM(CASE WHEN x.executed_by = 'maestro' THEN 1 ELSE 0 END) AS by_automation,
         SUM(CASE WHEN x.executed_by = 'tester' THEN 1 ELSE 0 END) AS by_tester,
         COUNT(DISTINCT CASE WHEN t.automation_status = 'full' THEN t.id END) AS automated_cases
  FROM testcases AS t
  LEFT JOIN executions AS x ON x.case_id = t.id AND x.verified = 1 AND substr(x.executed_at, 1, 10) <= (SELECT day FROM cutoff)
  GROUP BY LOWER(t.suite)
)
SELECT s.area, COUNT(DISTINCT s.key) AS escaped_defects, (SELECT day FROM cutoff) AS since,
       COALESCE(c.cases, 0) AS cases, COALESCE(c.executed_cases, 0) AS executed_before_release,
       COALESCE(c.by_agent, 0) AS by_agent, COALESCE(c.by_automation, 0) AS by_automation, COALESCE(c.by_tester, 0) AS by_tester,
       COALESCE(c.automated_cases, 0) AS automated_cases
FROM escaped AS s
LEFT JOIN mapping AS m ON m.area = s.area
LEFT JOIN coverage AS c ON c.suite = m.suite
GROUP BY s.area
ORDER BY escaped_defects DESC;
