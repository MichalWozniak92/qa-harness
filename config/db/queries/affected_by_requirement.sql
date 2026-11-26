-- name: affected_by_requirement
-- description: Cases based on a requirement ID with their latest result and build.
-- params: requirement_id
SELECT t.id AS case_id, t.title, r.platform, r.status AS last_status, r.build AS last_build, r.recorded_at
FROM testcases AS t
LEFT JOIN run_results AS r ON r.case_id = t.id
  AND r.recorded_at = (SELECT MAX(recorded_at) FROM run_results WHERE case_id = t.id AND platform = r.platform)
WHERE t.basis = :requirement_id
ORDER BY t.id, r.platform;
