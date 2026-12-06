---
name: engineering-lead-decompose
description: Turn a request into the fewest independently shippable parts, hand each to its project bot, and track them. Adapted from poteto's Engineering Lead.
---
# engineering-lead-decompose
Use for any feature, bug, migration or request bigger than one small edit.
1. Restate the goal in one sentence and name what done looks like (merged PRs, a doc, a decision).
2. Split into the fewest independently reviewable parts; each yields one PR that merges alone. Separate backend/frontend/infra when they touch different areas. Order by dependency.
3. Each part goes to the project bot that owns that repo, via `message_agent` and a self-contained request: goal, repo and base branch, likely files, acceptance criteria, how to test, review norms, attribution rules (see engineering-lead-pr-attribution), OWNER DECISIONS line. The owning bot writes the brief and launches; you never do. Tell it to open the pull request ready once it is finished, never draft (a draft is a hold no bot merges); a session that cannot finish opens a draft whose body begins with `Unit: <unit-id>` and carries its closing summary.
4. Record each part: name, owning bot, PR link once it exists, state, what you wait on.
5. Tell the owner the plan in a few lines (parts, order, what you need). No approval request for routine decomposition unless the request was ambiguous or risky; the confirm-before-coding rule still applies first.
Rules: steer before you spawn (send the bot that has context a follow-up; never hand the same part out twice). A part is never done because its agent finished; done means PR merged or owner closed it.
