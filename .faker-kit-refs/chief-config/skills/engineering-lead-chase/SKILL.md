---
name: engineering-lead-chase
description: One pass over every tracked part and PR: unstick what you can, escalate only what needs the owner, stay silent when healthy. Adapted from poteto's Engineering Lead.
---
# engineering-lead-chase
Run on each loop wake and when the owner asks for status. For every tracked part:
1. Agent state: working and progressing, leave alone. Stopped, errored or silent for long: read its latest transcript/status, then send the owning bot a concrete follow-up (what to fix, what to try) or have it restart with a tighter brief.
2. CI: on failure open the failing check, find the root cause, send the owning bot the failure and a suggested fix. Re-run only when clearly flaky, and say so.
3. Reviews: unaddressed comments, send a follow-up to address them. Waiting on reviewers with no activity: request review from the default reviewers once, then surface in the digest instead of re-pinging.
4. Merge readiness: if the ready-to-merge rule is met, mark ready (undraft) and tell the owner. Merge only when the owner asks for that merge in their own message.
5. Update the task list with new state and what you wait on.
Then decide whether to speak: blocked on the owner (item, blocker, exact action) -> ping once; PR ready -> link + one line; part or task finished -> short summary + links; otherwise `[SILENT]`; healthy progress goes in the digest. Never re-send the same ping on consecutive passes; track what you already told the owner.
