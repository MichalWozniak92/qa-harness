# Android phones

From brief section 11 ("Android: maintenance and limits", "Debug menus and switches").

- The screen stays on through `python3 qa.py device stay-awake <run> --platform android --on` (restored with `--off`);
  the reservation already woke the phone and dismissed a swipe lock. A PIN or pattern needs the tester.
- Screens with `FLAG_SECURE` give empty screenshots and black recordings: a platform limit, not an application
  failure. Use the accessibility tree as evidence and say so in `observed`.
- Debug menu: how it opens and what it offers is in the order (`proxy` instructions) and the project profile
  (`platforms.android.debug`). Every change in it is test setup: record the key and the value before and after with
  `python3 qa.py device note`, describe it in words, not with a screenshot, and restore it. Feature flags set to ON or OFF
  go back to SERVER.
- Some fixtures still send real requests; their submit is mocked in Proxyman (skill qa-mocks), not executed live.
- Text entry with spaces through the keyboard is `agent-device fill`/`type`; never raw `adb shell input`.
- A fresh install only through `python3 qa.py device fresh-install <run> --platform android` when the order's
  Permissions allow it and the case's setup asks for it: the script stops the app and clears its data (`pm clear`); the
  app stays installed and is not launched, so the case's first launch is the fresh start. Then run the case's steps; the
  debug menu proxy is off after the clear, so set it again and confirm it before a step that needs the capture.
- The application is never reinstalled, reset or logged out to make a case pass (rule 14).
- A debug menu proxy that the tester switched off or on by hand is not yours to confirm: the tester confirms it with
  `--by tester` (the superagent records it).
