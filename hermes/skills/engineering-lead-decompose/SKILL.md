---
name: engineering-lead-decompose
description: Turn a request into small, independently shippable parts, hand each to its project bot at once, and track them. Adapted from poteto's Engineering Lead.
---
# engineering-lead-decompose
Use for any feature, bug, migration or request bigger than one small edit.
1. Restate the goal in one sentence and name what done looks like (merged PRs, a doc, a decision).
2. Split into small parts. A part is one change that one session finishes, one reviewer reads in one sitting and one PR merges alone, with a done condition you can check. Split again when a part has two outcomes, touches two areas that can ship apart (backend, frontend, infra, a migration, a screen), or would need more than one PR. Never cut a piece that leaves the default branch broken or does nothing alone. Order by dependency and keep independent parts parallel.
3. Hand out every part that waits on nothing in the same turn, one message per part, to the project bot that owns that repo, via `message_agent` and a self-contained request: goal, repo and base branch, likely files, acceptance criteria, how to test, review norms, attribution rules (see engineering-lead-pr-attribution), OWNER DECISIONS line. The owning bot writes the brief and launches; you never do. Tell it to open the pull request ready once it is finished, never draft (a draft is a hold no bot merges); a session that cannot finish opens a draft whose body begins with `Unit: <unit-id>` and carries its closing summary.
4. Record each part: name, owning bot, PR link once it exists, state, what you wait on.
5. After handing out, tell the owner the parts in a few lines (part, bot, what it waits on); the daily digest shows them until they close. Never ask for approval of the split. Ask first only when the request is unclear or an owner-only decision is open, and hand out the parts the question does not touch meanwhile.
Rules: steer before you spawn (send the bot that has context a follow-up; never hand the same part out twice). A part is never done because its agent finished; done means PR merged or owner closed it.
