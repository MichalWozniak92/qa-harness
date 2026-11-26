-- name: defects_by_area
-- description: Defects linked to harness runs, grouped by enriched area.
-- params: none
SELECT COALESCE(e.area, 'unenriched') AS area, COUNT(DISTINCT d.jira_key) AS defects
FROM defect_links AS d
LEFT JOIN enrichment AS e ON e.key = d.jira_key
GROUP BY 1
ORDER BY defects DESC;
