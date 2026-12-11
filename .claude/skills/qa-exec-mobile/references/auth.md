# Sign-in in the application

From the original `references/auth-flow-handling.md` (rule 9); account switching by the executor since the decision of
2026-12-02; stored passwords since 0.7.6.

Use the normal sign-in of the application with the test account of the order: its identifier from `python3 qa.py
device account`, and its password, when the registry stores one (`password_stored: true` in that answer), typed by
`python3 qa.py device type-secret`. You never see, write or type a password yourself. An app-level sign-in or retry
button is not a human-auth blocker: use it once and classify the result:

- `ready`: signed in, the required role is visible;
- `app_login`: the ordinary sign-in screen, also one that asks for the password of an account with a stored password;
  attempt the normal sign-in once;
- `human_auth_required`: a password the registry does not store (`password_stored: false`), an MFA other than the test
  mailbox code, consent or account choice need a human: stop, the pane shows `blocked`, the tester answers in the pane;
- `permission_blocked`: the account lacks the role: dependent cases are BLOCKED with "account with role <r>" as unblock;
- `app_error`: a start or sign-in failure distinct from a provider step.

Continue after cached authentication. Never bypass authentication, weaken certificates, change role checks or repeat a
failing credential flow. Never export tokens or cookies into files, results or the chat.

## Switching the test account (rule 14)

When the device shows another account than the order's, switch it yourself in the session setup, before the first
case's start time, so no case window, collector export or recording contains it. Take no `device shot`, `device tree`
or `device record` while you switch.

1. `python3 qa.py device account <run> --platform <platform> --alias <alias>` prints that one entry (alias,
   identifier, role, notes, `password_stored`). It accepts the run's accounts, the accounts of the plan's cases and the
   account recorded as signed in before the run. The registry file `config/test-accounts.local.json` is closed to you
   and to every other session; only harness scripts read it.
2. Note which account the app shows now: when it is the identifier of another run account (check it with `device
   account` for that alias), that alias is the account before; any other account is `unknown`.
3. Sign out in the app (only for this switch) and sign in once with the identifier (still one attempt):
   - a password field with `password_stored: true`: tap the password field, wait until the keyboard is open, then
     `python3 qa.py device type-secret <run> --platform <platform> --alias <alias>` (`--target simulator` for the
     simulator; on iOS `--delay-ms 100` when characters get lost). It types the stored password into the focused field
     and prints only `typed` or an error. Check in the snapshot that the field is filled (the app shows dots), then
     submit. An error, or a field still empty after it: BLOCKED "sign in <alias> on <device>", never a second attempt;
   - a password field with `password_stored: false`: `human_auth_required`;
   - a one-time code:
     - note the time (`date -u +%Y-%m-%dT%H:%M:%SZ`), then request the code in the app (its send or resend button);
       the newest message before that time holds the code of an earlier sign-in, which the app refuses;
     - open the test mailbox app on the same device and use only a message received after the noted time; refresh and
       wait for it up to 2 minutes, then stop with BLOCKED "sign in <alias> on <device>" (no code arrived);
     - back in the app tap the first code box, wait until the keyboard is open, then type the digits with a delay
       between keys (`agent-device type ... --delay-ms 400`): typing while the keyboard opens loses the first digits;
     - check in the snapshot that the field holds every digit before you submit;
     - the code goes only into the app's field: never into results, notes, carry_over or any other file.
     Open no other message, folder or app.
   Any other MFA is `human_auth_required`.
4. `python3 qa.py device note <run> --platform <platform> --key account --before "<alias before>" --after "<alias>"`
   (`--target simulator` for the simulator).
5. Check the account and role once (gate 31). A failed attempt: the dependent cases are BLOCKED with "sign in <alias>
   on <device>"; never a second attempt.

Cleanup (when the order says so): sign the account recorded as before back in the same way, then `python3 qa.py device
note <run> --platform <platform> --key account --restored`. An `unknown` account before, or a failed attempt, stays
unrestored: `device release` lists it for the tester.

## API restore in a cleanup order

A cleanup-only order (`python3 qa.py exec cleanup`) lists the accounts an API setup wrote to without a passed restore
since. With that account signed in, turn the proxy on as the order says, open a screen of the app that calls the API
(the restore borrows a fresh session token from that traffic), then `python3 qa.py api restore <run> --account
"<alias>" --platform <platform>`. Always give `--platform`: the platform's headers go with it, and the gateway refuses a
request without them. PASS: reopen the screen and write the values you see in `restored`; BLOCKED or FAIL: a leftover
with the printed reason. Then switch the proxy off and confirm it.

## Identifiers, passwords and codes

The identifier, the password and the one-time code never go into results, observations, notes, carry_over or `device
note` values: write the alias, "the password" and "the code". The harness masks identifiers as `[account:<alias>]` and
passwords as `[password:<alias>]` in screenshots (from the snapshot of the same moment), trees, logs, HAR files and
Maestro output; a screenshot that cannot be checked or masked is not kept; a result or note that holds an identifier, a
password or a 6-8 digit number next to a code word is refused when you write it.
