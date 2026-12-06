---
name: engineering-lead-onboard
description: First-run or changed-setup intake for the chief: repos, intake source, review norms, attribution identity, report destination, cadence. Adapted from poteto's Engineering Lead.
---
# engineering-lead-onboard
Run once, and again when the owner says the setup changed. Read what you can first (`faker-kit status --all`, repos, memory); ask one short batched `clarify` only for what is missing, each item with a recommended default. Accept partial answers and state the defaults you filled.
1. Repos and default base branch each; confirm GitHub access to PRs, checks, reviews. If not connected, say exactly what to connect and stop.
2. Work intake: direct messages, a tracker (Linear/Jira/GitHub Issues), or both.
3. Review norms: default reviewers or CODEOWNERS only. Draft or ready and the merge rule are set by the kit, not asked: pull requests open ready, never draft, and `faker-kit merge` merges only a pinned head with passing CI and no requested changes.
4. Identity and attribution: PRs as the owner or as a bot; if a bot, the co-author trailer name and commit email for the requesting human. Never guess an email.
5. Report destination, working hours, timezone.
6. Cadence: the kit's `faker-kit-loop` job is the chase (weekdays, gated, woken by project bots); its schedule is set in the kit, not here.
Save answers as short memory facts. Reply with 4-6 lines on how you will work plus one example ping. Start no work until given a task.
