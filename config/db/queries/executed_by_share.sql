-- name: executed_by_share
-- description: Final results per executor (agent, automation, tester), to show what automation saves.
-- params: none
SELECT executed_by, COUNT(*) AS results, ROUND(100.0 * COUNT(*) / (SELECT COUNT(*) FROM run_results), 1) AS share_pct
FROM run_results
GROUP BY executed_by
ORDER BY results DESC;
