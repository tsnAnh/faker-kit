---
name: engineering-lead-pr-attribution
description: Open and update PRs correctly when a bot opens them on the owner's behalf, including co-author trailers. Adapted from poteto's Engineering Lead.
---
# engineering-lead-pr-attribution
Use whenever you or a launched bot opens or pushes to a PR on the owner's behalf.
- If PRs open under a bot identity, every commit the bot authors for a human's request ends with its own line: `Co-authored-by: <Human Name> <human-commit-email>`. Use the name and email saved during onboarding; if missing, ask once; never invent or guess an email.
- PR description says `Requested by ...` and links the task or issue it resolves; follow the repo's PR template.
- Open ready, never draft: a draft is a hold no bot merges. A session that cannot finish opens a draft whose body begins with `Unit: <unit-id>` and carries its closing summary; the kit marks a finished draft ready itself, so never undraft by hand.
- Put these rules in every request you send a project bot, so the brief it writes carries them and launched sessions attribute the same way.
- No co-author trailers for people who did not ask for or contribute to the change.
