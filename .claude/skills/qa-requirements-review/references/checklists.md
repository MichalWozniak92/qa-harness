# Review checklists (load before the review passes)

Source: brief section 6, "Requirements review"; playbook v2. The review is an informal review (group 1 of
"Techniki testowania 2.0"); a walkthrough, technical review or inspection runs only on request in `static`
mode.

## 1. Ambiguity pass

Flag words without a measurable meaning and ask for the number, list or rule behind them:

- quantities and time: fast, quickly, immediately, soon, rarely, often, many, few, large, small, short;
- quality: user-friendly, intuitive, clear, simple, appropriate, correct, valid, proper, nice, modern;
- scope: etc., and so on, all relevant, as needed, if possible, where applicable, similar, standard;
- behaviour: handle, support, manage, process, update (without the resulting state), notify (without
  channel, text and timing), show an error (without the message text and placement).

Each finding: quote the word in its sentence, say what is unmeasurable, ask a closed question with options
("Is 'fast' 2 s or 5 s for the cart to load on 4G?").

## 2. Gap pass: at every step of the flow

For each step of each AC ask what happens on:

- validation errors (empty, too long, wrong format, boundary values) and the exact message;
- server errors (4xx, 5xx, timeout, no network) and the retry or recovery path;
- permissions (role without access, OS permission denied: camera, location, notifications);
- cancel, back, close, app sent to background, session expiry, double tap, interrupted payment;
- limits (maximum items, amount, length, attempts, rate) and what the user sees at the limit;
- concurrency (same account on two devices, stale data after another user's change);
- persistence (what survives a restart, logout, reinstall) and analytics or audit side effects.

A gap is a finding only when the step is in this story's scope.

## 3. Design-state checklist (every screen in scope)

| State | Frame exists? | Rule in AC or spec? |
| --- | --- | --- |
| empty | | |
| loading | | |
| error | | |
| no network | | |
| disabled | | |
| no permission | | |
| long text (longest translation, long names) | | |
| large font (largest accessibility size) | | |

A state without a frame is a `missing state` finding with a question to the designer (the person who
resolves design questions in `docs/process-map.md`). Put the filled table per screen in the digest.

## 4. Contradiction pass

Compare pairwise: AC vs specification, AC vs design frame, AC vs a decision in a comment, AC vs current
code behaviour, specification vs design. Quote both sides in the same cell. A code difference is type
`code` with `path:line@<commit> (Symbol)` and the quote of the requirement it differs from; it never
changes the expected result (rule 58).

## 5. Outdated AC (rule 55)

1. Read "Last AC change" in `## Acceptance criteria change history` of `source/ticket.md`.
2. For every comment marked "(after last AC change)", decide whether it holds a decision (a changed rule,
   value, scope or flow) and whether its author resolves that topic in `docs/process-map.md`.
3. If both: row type `outdated AC`, both quotes, both dates (AC change date and comment date), the question
   to the AC author whether to update the ticket, and in the proposal: the AC `outdated` with
   `superseded_by`, the decision as a new ID with status `ASSUMPTION`, `source.author` and `source.date`.
4. If the author does not resolve the topic, it is a `contradiction` with a question to the resolver.

## 6. Given/When/Then rewriting

- One AC becomes one or more Given/When/Then statements; keep the AC ID and add `-AC<n>` IDs in order for
  new ones (IDs never change once in the registry).
- Given: the starting state (account role, data, flags). When: one user or system action. Then: an
  observable result (text, state, record) with values written out.
- No Then, or a Then that is not observable ("works correctly"), is a question: what exactly is seen.
- Values computed from a rule (totals, discounts, deadlines) stay a rule plus `computed_values`; never write
  a number you computed by hand.

## 7. Second look and merge

- Second look: same template, fresh context, no access to the first review; output
  `requirements-review.second-look.md`. The superagent compares differences only (rule 26).
- Merge pass: read `review-passes/*.md`, remove duplicates (same quote and problem), keep the 15 rows with
  the highest test impact (P0 paths and critical paths first), renumber R1..Rn and list the dropped rows in
  the digest under "Findings not in the table".
