# Test techniques: taxonomy, rules and selection (load before choosing techniques)

Every case is designed with an explicit technique, a test basis and a coverage item (rule 32). The
article "Techniki testowania 2.0" gives only the classification; the rules of application come from the
ISTQB CTFL 4.0 syllabus. Each block below names its source.

## Taxonomy: four groups by what is tested

Source: Techniki testowania 2.0, testerzy.pl

The article replaces the black-box and white-box split with four groups by the object under test.
Techniques of a higher group can be applied to a lower one: a technical review works on functions and
code, data techniques work when testing functions.

| Group | Techniques | Where in the harness |
| --- | --- | --- |
| 1. Testing documentation | Informal review, walkthrough, technical review, inspection | `review` and `static` modes, discovery |
| 2. Testing data | Equivalence partitioning, boundary values, combinatorial methods, classification trees, orthogonal arrays | Form fields, API parameters, configurations, data generators |
| 3. Testing functions | Specification coverage (requirements, use cases, stories), state transitions, decision tables, cause-effect graphs, random testing, fault attack | App paths, business rules, robustness |
| 4. Testing code | Data flow, condition testing, statement coverage, path testing, mutation testing, control flow, call graphs | Static analysis lenses in discovery and `static` mode; the harness does not measure code coverage (developers do) |

## Rules of application

Source: ISTQB CTFL 4.0 (chapter 4: black-box, white-box and experience-based techniques)

| Technique | When | Coverage rule | Script |
| --- | --- | --- | --- |
| Equivalence partitioning | Every field, parameter, configuration, response type | Split input and output domains into valid and invalid partitions; cover each partition at least once; test invalid partitions one at a time so one error does not mask another | `python3 qa.py design boundaries --spec <field.json>` lists the partitions |
| Boundary value analysis | Ordered partitions: numbers, lengths, dates, amounts, counts | Two-value BVA: each boundary and its closest neighbour in the adjacent partition. Three-value BVA: each boundary and both neighbours. Two-value by default, three-value for P0 | `python3 qa.py design boundaries --spec <field.json>` (three-value for P0) |
| Decision table testing | Business rules combining conditions and actions | Conditions and actions in rows, rules in columns; collapse impossible or irrelevant columns; cover every feasible column | `python3 qa.py design decision-table --table <table.json>` |
| State transition testing | Objects with a life cycle: order, account, session, cart, onboarding, connectivity, app in background and foreground | A state diagram or table. Minimum: all states. Default: all valid transitions. P0: also invalid transitions | none: list states and transitions in the case coverage items |
| Use case and user story testing | User paths with AC | Main, alternative and exception scenarios each at least once; every AC in Given/When/Then covered | none |
| Combinatorial testing, orthogonal arrays | Many parameters: device, OS, language, flag, role | All pairs by default; full combinations only for small P0 sets; the script builds the matrix, never the model | `python3 qa.py design pairwise --params <params.json>` |
| Classification tree | Complex input structures | Classifications and classes from the tree, combined as above | pairwise on the classes |
| Cause-effect graphing | Complex cause and effect logic | The graph becomes a decision table | decision table script |
| Random testing | Robustness to unusual data | Data from a generator with a recorded seed, so the result is reproducible | `python3 qa.py testdata --spec <generator> --seed <seed>` |
| Fault attack (error guessing) | Error-prone places | Attacks from the defect history (`python3 qa.py stats defects_by_area`, by area and symptom type), `docs/triage-lessons.md` and the mobile list: interruption, network loss, background, rotation, denied permission, low storage, language, large font, double tap, back | device conditions are set by the executor's script |
| Exploratory testing | New or weakly described areas | Experience-based, outside the article's taxonomy. Sessions with a charter and a time box; the charter has goal, area, accounts and data, time box and hypotheses, each with a source (defect history, triage lessons, a plan risk or a code-map risk spot). The executor records notes with evidence and each hypothesis as confirmed, refuted or not checked | none |

Expected values computed by a rule (total, discount, limit, deadline) come from
`python3 qa.py design computed --registry requirements/<KEY>.json [--id <REQ-ID>]`; the case states
"computed from <REQ-ID>" and sets `computed_from` (rule 63).

## Technique selection matrix

Source: harness brief section 6, built on the ISTQB CTFL 4.0 rules above

| Test basis | Techniques |
| --- | --- |
| Field with a range or a length | Equivalence partitioning and boundary values |
| Field with a format (e-mail, phone, code) | Equivalence partitioning and fault attack |
| Rule with several conditions | Decision table; with many conditions a cause-effect graph |
| Object with a life cycle or a screen with modes | State transitions |
| User path with AC | Use cases and AC in Given/When/Then |
| Many configuration parameters | Pairwise |
| Integration and network errors | Equivalence partitions of responses (2xx, 4xx, 5xx, timeout) through mocks, and fault attack |
| Document or code in `static` mode | Group 1 review techniques; for code the group 4 lenses |

## Planner rules that follow from the techniques

Source: ISTQB CTFL 4.0 coverage rules, harness rules 32, 49, 56, 58, 59 and 63

- Data first: a case is split into data variants from partitions and boundaries; the data comes from the
  test-data generators (rule 36).
- Three fields on every case: technique, basis (registry ID, risk ID, spec section or named heuristic,
  never `file:line`) and coverage item (which partition, boundary, column or transition).
- Coverage summary in the plan: how many partitions, boundaries, columns and transitions are covered, and
  the gaps written out.
- Over the scenario limit or the time box: cut by risk with the timebox script; keep critical paths and P0
  first; record the remaining risk of each cut case.

## Input file formats for the scripts

- Field spec: `{"name": "quantity", "type": "integer", "min": 1, "max": 99}`; types integer, decimal
  (`step` 0.01 by default), length, date (`YYYY-MM-DD`, step in days).
- Pairwise params: `{"platform": ["ios", "android"], "language": ["en", "de"], "role": ["guest", "member"]}`;
  optional constraints file: a list of forbidden partial assignments.
- Decision table: `{"conditions": [{"name": "member", "values": [true, false]}], "actions": ["free_shipping"],
  "rules": [{"when": {"member": true}, "then": {"free_shipping": true}}], "default": {"free_shipping": false},
  "impossible": []}`; an undefined action or a conflict between rules is a question, never a guess.
- Time box: the draft plan or a JSON list of cases with id, title, priority, estimate_minutes and optionally
  area, ac, critical_path, risk_weight.
