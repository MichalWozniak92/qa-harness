# iPhone and the iOS simulator

From brief sections 8 and 11 and the step 0 and step 4 checks (decision log C2, C4, C5, Y-rows).

## Devices
- The iOS executor holds one physical iPhone (CoreDevice, `device-session-ios.json` → `device.serial` is the UDID) and,
  for cases with automation, a simulator in the same session (`simulator`: name, UDID, its own agent-device session and
  the harness build of the commit under test). Maestro never drives the physical iPhone; it runs only on the simulator
  (`python3 qa.py exec maestro` picks it). The agent finishes `partial` cases on the simulator.
- agent-device on the iPhone: `--platform ios --udid <serial>`; the first `open` builds the signed AgentDeviceRunner and
  takes longer (keep the phone unlocked). On the simulator: `--platform ios --udid <simulator udid>`.
- A session opened while the CoreDevice tunnel was down stays broken after the tunnel comes up (`open` time-outs, a
  tunnel or connection error; 2026-12-06): close that session and open a new one once instead of retrying it; if the new
  one fails the same way, return BLOCKED for the tester with the error (`python3 qa.py device health` names the layer).
- There is no stay-awake on iOS: the tester keeps Auto-Lock at Never for the session; a locked phone stops the
  reservation (gate 28). When the phone locks during a batch, the pane shows `blocked` and the tester unlocks it.

## Debug menu and proxy
- The order's proxy instructions say how the debug menu opens and where the proxy is set. Frameworks that ignore the
  system proxy (Flutter) use the debug menu on iOS too; the setting may reset on every launch: set it again after a
  launch and confirm each time (`python3 qa.py device proxy-confirm`).
- Wi-Fi proxy in Settings (`system` method on the iPhone, and the system part of `app_debug_menu+system`, confirmed
  with `--channel system`): Settings > Wi-Fi > (i) of the network > Configure Proxy > Manual > Server and Port > Save;
  restore to the value seen before (usually Off). Use the labels of the phone's language (`ios_settings_labels` in the
  profile). The proxy is stored per Wi-Fi network. After the debug menu proxy is on, iOS may ask whether the app may find
  devices on the local network: Allow (Proxyman runs on the Mac in the local network).

## Fresh install (iPhone)
Only when the order's Permissions allow it and the case asks for it. Deleting the app does not clear all of its data
until the phone restarts, so `python3 qa.py device fresh-install <run> --platform ios` deletes the app, restarts the phone
and opens TestFlight. The restart ends your agent-device session: open it again on TestFlight, install the run's build
there and `--confirm` (`references/agent-device.md`, TestFlight). A locked phone after the restart: ask the tester in the
pane to unlock it, then `--resume`. The app stays unlaunched until the case's first step.
- Launch arguments (`-<UserDefaults key> <value>`, `-AppleLanguages "(pl)"`) go through `python3 qa.py device condition`
  (language) or the order; after such a launch attach the session without `--relaunch`, which would drop them.
- AssistiveTouch (shake to open some debug menus) is off by default because it shows on screenshots; switch it on only
  when the order says so, record it with `python3 qa.py device note` and switch it off in cleanup.

## Evidence and logs
- `python3 qa.py device shot|tree|record ... --platform ios [--target simulator]`: screenshots of the iPhone come from
  CoreDevice without an agent session; trees from your agent-device session.
- While agent-device `logs start` streams on the physical iPhone, screenshots can be black and `logs stop` ends the app:
  take screenshots with the app in the foreground and leave log streaming to the collector.
- Crash reports (`.ips`) are read by the collector; never run `idevicecrashreport` without `-k`.

## Push notifications (physical iPhone)
Open Notification Center from the Home Screen by swiping down from the top; open a banner by swiping it right (a tap
only moves it). Cold start: end the app's process first, then open the push. `simctl push` on the simulator does not
test delivery from the backend.
