# AGENTS.md

faker-kit is a kit of agent skills for Claude Code plus the Hermes bot module in `hermes/`. Vendored plugins under `plugins/` mirror upstream through the rules in `upstream/`; never hand edit them. `.github/workflows/ci.yml` lists the checks. The kit has no unit tests: prove behavior with an e2e step that drives the real entry point (`hermes/e2e/run_dispatch_e2e.py`, `scripts/e2e/kit-e2e.mjs`). Pull requests merge only through `faker-kit merge`. Coding sessions implement repository changes only. Existing ops units opened by older versions may still close with `faker-kit loop close <unit> --as verified --evidence -` and the report on stdin. A key the owner lists in `ssh_allow` is for `ssh -i` only, never read. A `DELIVERABLE: mockup` unit opens no pull request either: the session returns one self-contained HTML block in its final message, the unit closes the same way on that message, and the project bot returns the files on the surface the owner asked on. Units record `--origin`.

## Review guidelines

REVIEW.md is the review checklist and its Blocking rules are P1; items 2 to 5 hold the merge-gate, secret and guard invariants. Do not comment on what CI enforces.

## Missing tool, unclear card

A launch with no T3 project refuses with the `faker-kit t3 map OWNER/REPO <id> --list-stdin` step to run first (the chief may run `launch --project` itself: owner decision, part 424). A scheduled job's `clarify` question names the PR, part, unit or repository and what it asks, or the guard rejects it.
