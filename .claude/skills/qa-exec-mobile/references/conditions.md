# Device conditions (brief section 11, rule 14)

`python3 qa.py device condition <run> --platform <platform> <condition> [value] [--target simulator]` sets one
condition and records the value before and after in the device session; `--restore` puts it back, `--read` shows it.
Release restores whatever is still changed (gate 12). Defaults: airplane `on`, dark_mode `dark`, text_size
`extra-extra-large`, rotation `landscape`, language `pl`, slow_network `gsm`.

| Condition | Android phone | iPhone | iOS simulator |
| --- | --- | --- | --- |
| airplane | script (connectivity service) | you, in Control Center, then `--confirm` | not available: the simulator uses the Mac's network |
| dark_mode | script | script (CoreDevice appearance) | script |
| text_size | script (font scale) | script (CoreDevice text size) | script (content size) |
| rotation | script | script (CoreDevice orientation) | script (agent-device orientation) |
| language | script (app language) | script (launch arguments, relaunches the app) | script (launch arguments) |
| slow_network | emulator only; phone: BLOCKED until Proxyman rules (build step 8) | BLOCKED until build step 8 | BLOCKED until build step 8 |

When the answer is an `executor_step` (exit 4), do the step on the device and confirm:
`python3 qa.py device condition <run> --platform ios airplane on --confirm --before off`, and after the case
`python3 qa.py device condition <run> --platform ios airplane off --confirm --restore`.

Airplane mode cuts the app off; the cable keeps the device connected, so agent-device and the collector still work.
Turn it off before the step that needs the network again and before the batch ends. A dark mode, text size or language
change can restart parts of the UI: take a snapshot before the next action. Never change a condition the order does
not name.
