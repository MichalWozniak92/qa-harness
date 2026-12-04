# agent-device on phones

Adapted from the original harness (`docs/agent-device.md`) and brief section 11. agent-device is the only device
control backend of the harness; it runs outside the sandbox (`agent-device *` in `excludedCommands`) because it needs
the local adb server and its daemon.

## Session
- Every run has its own session: `--session qa-<run_id>-<platform>` (the order names it). Open it once per batch:
  `agent-device open <app_id> --platform android --serial <serial> --session <name> --foreground` (iOS: `--platform ios
  --udid <udid>`). It returns the first
  interactive snapshot with `@refs`. Resuming: continue from the current state, do not reopen a live session.
- Before Maestro runs, `python3 qa.py exec maestro` closes your session (one driver at a time); open it again after.
- A fresh install on the iPhone restarts the phone, which ends your session. When `python3 qa.py device fresh-install`
  prints that TestFlight is open, open the session again on TestFlight: `agent-device open com.apple.TestFlight
  --platform ios --udid <serial> --session <name> --foreground`. When it prints that the iPhone is locked, stop and ask
  the tester in the pane to unlock it (the pane shows `blocked`; the case stays BLOCKED with "unlock the iPhone, then
  fresh-install --resume" if nobody answers); after the answer run `python3 qa.py device fresh-install <run> --platform
  ios --resume`, then open the session as above.
- End the batch that has cleanup with `agent-device close --session <name>`.

## Loop
- Refs belong to one snapshot generation: after a `--settle` diff or a `python3 qa.py device tree` call the earlier
  refs are superseded ("needs a complete snapshot", "minted from a superseded snapshot generation"); run
  `snapshot -i` before the next press by ref (first demo).
- Act with `press|click|fill|longpress <target> --settle` or `scroll <dir> --settle`, `back --settle`: the command waits
  for a quiet UI and prints the diff. Continue from the diff; run `snapshot -i` only when the diff lacks the next target
  or did not settle. `--level digest` keeps answers short.
- Targets: refs exactly as printed (`@e12`, `@e12~s4`); when you write a selector, the order is `id=` (the element
  id, in Flutter the Semantics identifier), then `label=` (accessibility label), then a selector relative to an element
  with an id, the visible text last (decision 2026-12-01). An element you reach without an id goes into `carry_over`
  as a testability gap.
  Quote selectors with spaces: `press 'label="Clear all"'`. Coordinates only when the snapshot has no semantic
  target; note that as a testability gap in `observed`.
- Verify with `wait text "..."`, `wait <selector>`, `wait absent <selector>`, `is <predicate> <selector>` or `get`.
  A bare screenshot is not verification.
- No pipes, grep or jq around agent-device: output the full command.

## Pitfalls that look like failures
- Commands return before the app finishes loading: check the settled UI before the next action.
- "Still finishing a previous command": `close` the session, then `open` it again on the same device.
- Gesture coordinates are points (pixels divided by the screen scale, usually 3) and must stay inside the viewport.
- Recordings always go to an absolute path in the run folder (`python3 qa.py device record` does that); otherwise the
  gesture telemetry lands in the repository. The touch overlay can drift from the video: cut clips by video time.
- Physical iPhone: black screenshots while `logs start` is active; `logs stop` ends the app (`references/ios.md`).

## Never
`install`, `reinstall`, `uninstall`, `settings`, `proxy`, `push`, `shutdown`, `boot`, `connect`, `auth`, `mcp`,
`plugins`, `metro`, `telephony` (the guard refuses them; rule 14). Apps are installed and reset only by `python3 qa.py
device fresh-install`.

## TestFlight (the one exception)
During a fresh install on the iPhone, after the script opened TestFlight: find the app of the run (its name or bundle
ID from the script's message), tap Install (or Update), wait until its button reads Open and never tap Open, so the app
stays unlaunched for the case. If TestFlight shows several builds, open the app's Previous Builds and install the run's
build. Touch nothing else in TestFlight (no other app, no settings, no sign-in), then `python3 qa.py device
fresh-install <run> --platform ios --confirm` and open the session on the app under test again.
