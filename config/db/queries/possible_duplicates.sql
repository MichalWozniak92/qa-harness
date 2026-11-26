-- name: possible_duplicates
-- description: Up to 5 issues whose title, summary or steps match the draft text (FTS5), optionally narrowed to an area. The tester decides.
-- params: text (FTS5 query built by qa_db.fts_query), area (optional, default '')
SELECT f.key, i.status, COALESCE(e.summary, i.title) AS one_line
FROM issues_fts AS f
JOIN jira_issues AS i ON i.key = f.key
LEFT JOIN enrichment AS e ON e.key = f.key
WHERE issues_fts MATCH :text
  AND (:area = '' OR e.area = :area)
ORDER BY bm25(issues_fts)
LIMIT 5;
