---
name: engineering-lead-chase
description: One pass over every tracked part and PR: unstick what you can, escalate only what needs the owner, stay silent when healthy. Adapted from poteto's Engineering Lead.
---
# engineering-lead-chase
Run on each loop wake and when the owner asks for status. For every tracked part:
1. Agent state: working and progressing, leave alone. Stopped, errored or silent for long: read its latest transcript/status, then send the owning bot a concrete follow-up (what to fix, what to try) or ask it to replace the unit once with a tighter brief (the bot writes it).
2. CI: on failure open the failing check, find the root cause, send the owning bot the failure and a suggested fix. Never re-run, cancel or start a workflow run. If a failure looks flaky, say so in the follow-up. The kit itself runs `faker-kit session ci` and follows red CI up with the owning session; you never run it, so your follow-up adds the root cause and the suggested fix.
3. Reviews: unaddressed comments, send a follow-up to address them. Waiting on reviewers with no activity: request review from the default reviewers once, then surface in the digest instead of re-pinging.
4. Merge readiness: when the head's checks are green and nobody requested changes, tell the owner it is ready to merge. The kit marks a finished draft ready and lands simple pull requests itself, so never undraft by hand (`faker-kit loop ready` does it). Merge only when the owner asks for that merge in their own message, with `faker-kit merge`.
5. Update the task list with new state and what you wait on.
Then decide whether to speak: blocked on the owner (item, blocker, exact action) -> ping once; PR that only the owner can merge -> link + one line; part or task finished or dropped -> one line of outcome + link; otherwise `[SILENT]`; healthy progress goes in the digest. Never re-send the same ping on consecutive passes; track what you already told the owner.
