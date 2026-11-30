# Sign-in in the application

From the original `references/auth-flow-handling.md` (rule 9).

Use the normal sign-in of the application with the test account named in the case's preconditions (full identifier,
never a password in any file). An app-level sign-in or retry button is not a human-auth blocker: use it once and
classify the result:

- `ready`: signed in, the required role is visible;
- `app_login`: the ordinary sign-in screen; attempt the normal action once;
- `human_auth_required`: credentials, MFA, consent or account choice need a human: stop, the pane shows `blocked`,
  the tester answers in the pane;
- `permission_blocked`: the account lacks the role: dependent cases are BLOCKED with "account with role <r>" as unblock;
- `app_error`: a start or sign-in failure distinct from a provider step.

Continue after cached authentication. Never bypass authentication, weaken certificates, change role checks or repeat a
failing credential flow. Never export tokens or cookies into files, results or the chat.
