# AGENTS.md

faker-kit is a kit of agent skills for Claude Code plus the Hermes bot module in `hermes/`. Vendored plugins under `plugins/` mirror upstream through the rules in `upstream/`; never hand edit them. `.github/workflows/ci.yml` lists the checks. The kit has no unit tests: prove behavior with an e2e step that drives the real entry point (`hermes/e2e/run_dispatch_e2e.py`, `scripts/e2e/kit-e2e.mjs`). Pull requests merge only through `faker-kit merge`.

## Review guidelines

REVIEW.md is the review checklist and its Blocking rules are P1; items 2 to 5 hold the merge-gate, secret and guard invariants. Do not comment on what CI enforces.

## Missing tool, unclear card

A launch for a repository with no T3 project refuses with the `faker-kit t3 map OWNER/REPO <project-id> --list-stdin` step (the `t3_project_list` result on stdin, checked against the repository, written to guard.yaml and machine.yaml) to run before the same launch again (the chief may run `launch --project` itself); a scheduled job's `clarify` question must name the pull request, part, unit or repository and what it asks, and the guard rejects one that does not.
