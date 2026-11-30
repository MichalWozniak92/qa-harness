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
- Some fixtures still send real requests; their submit is mocked in Proxyman (build step 8), not executed live.
- Text entry with spaces through the keyboard is `agent-device fill`/`type`; never raw `adb shell input`.
- The application is never reinstalled, reset or logged out to make a case pass (rule 14).
