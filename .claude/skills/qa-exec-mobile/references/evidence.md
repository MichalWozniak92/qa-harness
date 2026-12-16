# Evidence

From brief sections 8 and 11 and the original `references/live-testing-evidence.md`.

- Names start with the case ID and contain the run ID and the platform: `screenshots/<case>-<run_id>-<platform>-<label>.png`,
  `a11y/<case>-<run_id>-<platform>-<label>.json`, `recordings/<case>-<run_id>-<platform>-recording.mp4` (the
  `python3 qa.py device` commands name them; never write evidence under another name, because two platforms run the same
  case at the same time). The collector writes `artifacts/<case>/<platform>/`. Executors save step screenshots and never
  read them; the collector keeps the full set (rule 51).
- Every PASS has the accessibility tree that contains the asserted text or identifier and a screenshot, both made
  between the case's start and end (gate 27; `validate_evidence.py` checks it before the Verifier). A loader, an off-screen
  control or an unreadable screen cannot prove a result: record the state you actually saw.
- Navigation and transitions: a short recording with the visible tap, about two seconds before and after.
- One screenshot per significant state; setup is described in words.
- Native evidence names the device, OS, installed build and environment (the result's `device` block does that).
- Mocked responses prove only the frontend (`Mocked FE`, rule 4): the rule proof of the case and platform with
  `effect_seen: true` goes into the evidence (gate 6, skill qa-mocks).
- Hide secrets and minimise personal data; screenshots stay in the private run folder.
