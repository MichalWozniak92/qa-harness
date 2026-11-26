"""Deterministic test design helpers (brief section 6).

The Planner picks test techniques and describes the cases; everything that can be computed is computed here:
equivalence partitions and boundary values of a field (boundaries), all-pairs and full combinations
(pairwise), collapsed decision tables (decision_table), expected values from requirement rules (computed)
and cutting a plan to a time box or scenario limit by risk (timebox).
"""
