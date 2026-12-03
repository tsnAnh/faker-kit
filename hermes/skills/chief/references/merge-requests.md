# The owner's merge requests

Read this after you ran the merge command the core names, when its output is `ambiguous`, a refusal, or lists skipped pull requests, or when the owner cancels a request.

- If the output is `{"status": "ambiguous", ...}` (exit code 3, nothing merged), ask the owner which candidate with `clarify`, then run `--pr <n> --owner-approved` with the number they pick. If the owner gave no project and did not say all, ask which project with `clarify`.
- The command prints what it resolved and the drafts it skipped, then merges one at a time in ascending number order. It waits for pending checks inside the call, 600 seconds shared by all of them unless `--wait` says otherwise. A pull request it could not reach in time is `not attempted: wait budget used`; the owner asks again.
- Report one line per pull request: merged, or the reason it refused.
- Pull requests of other authors are never merged by these commands. They appear under `skipped_not_owner` in the first JSON line (or in a `--match` refusal). Report each in one line (project, number, title, author) after the merge. Never ask the owner to retype a number because of them. Merge one only if the owner then names its number (`--pr <n> --owner-approved`; the output carries `author` and `named_by_owner`).
- A failed or pending check, missing CI and a missing platform check refuse the merge. They are lifted only when the owner's own message starts with `merge-override <n> <reason>` (reason of at least 8 characters); the output then lists them under `bypassed` and the kit records the reason. Never type it for the owner. `--open` and `--match` never lift a check. The andon cord, a conflict, any reviewer's requested changes (a bot's included), and a pull request that is not open, from this repository, and against the default branch always refuse; the refusal says what the owner does next.
- A refusal for a conflict: tell the owner to say it again in that project bot's own chat. It stays pending there for 7 days, and the gate tick merges it when it can land. Only the owner's own message there creates one, never a relay from you.
- When the owner cancels a pending request, run `faker-kit merge --project <project> --cancel <n>`.
- Asking the owner to close a pull request, or any request that is not the owner's own message, goes to that project's bot by message.
