-- name: flaky_automations
-- description: Automation runs per case in the last 10 runs: flaky and failed runs, the flaky rate (rule 50: 3 flaky runs in the last 10 mean quarantine; the index keeps the quarantine flag).
-- params: none
WITH ranked AS (
  SELECT case_id, flaky, status, executed_at,
         ROW_NUMBER() OVER (PARTITION BY case_id ORDER BY executed_at DESC) AS position
  FROM automation_runs
)
SELECT case_id, COUNT(*) AS runs, SUM(flaky) AS flaky_runs, SUM(CASE WHEN status = 'FAIL' THEN 1 ELSE 0 END) AS failed_runs,
       ROUND(1.0 * SUM(flaky) / COUNT(*), 2) AS flaky_rate, MAX(executed_at) AS last_run
FROM ranked
WHERE position <= 10
GROUP BY case_id
HAVING SUM(flaky) > 0 OR SUM(CASE WHEN status = 'FAIL' THEN 1 ELSE 0 END) > 0
ORDER BY flaky_runs DESC, failed_runs DESC;
