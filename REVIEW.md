# REVIEW.md

What reviewers check that no tool can. Human reviewers and the Claude review workflow both use this file. Anything CI's `lint`, `validate`, and `commit-messages` jobs enforce is out of scope here.

## Blocking

Mark these `[blocking]`. Each one names what to do instead.

1. **Unproven behavior change.** A change to what an owner or agent sees or does has no evidence from running it. Ask for the `verify-faker-kit` transcript of the feature it touches, or for an e2e step that fails without the change.
2. **A gate gets bypassed in Hermes.** A merge by any route but `faker-kit merge`, a merge that is not pinned to the exact head or that does not need a passing `push` or `pull_request` CI run of that head (the review workflow never counts), `--owner-approved` taken from anything but the owner's own message, a launch while the andon cord is pulled, or a unit tracked as a GitHub issue or label instead of a pull request. Ask for the kit command or the store file. The e2e scenarios `merge`, `merge-gate`, `owner-merge`, `pending-merge` and `launch` prove each refusal; a change that edits one of those steps to pass needs the owner's reason.
3. **A secret reaches argv, a log, a URL, or the repo.** A token, signing key, or prompt holding a key passed as a process argument, printed, logged, put in an error message, or committed. Ask for stdin, a header, or the bot profile's `.env`, and redaction. The launch prompt's status line holds one exception, a session report token derived by HMAC that the owner asked for (2026-12-02).
4. **A merge gate counts something editable.** A gate in `faker-kit merge` that accepts a person's or agent's comment, a review of an older head whose patch differs from this head's, a missing `security-review` status, or a status whose linked review-workflow run lacks a successful `security` job on the head as approval, or that counts any approval as CI evidence or as lifting a requested change. Ask for the review app's review or the `security` job's result on the exact head.
5. **The guard or a boundary gets weaker.** A change to `hermes/plugin/faker_kit_guard` that allows more, a new tool in a role's allowlist, or a new inbound endpoint without signature verification. Ask why, and for a guard e2e step that the old refusal still holds.
6. **A second way to do something.** A new pattern for a concern a ratchet rule already guards (Kanban only through `faker_kit_kanban.py`, GitHub reads through `Gh`, time through a `now` parameter, one cloud start through `Cloud.start`). Ask for the paved path.
7. **A workaround instead of a fix.** A retry, sleep, broad `except`, or special case that hides a failure whose cause is not understood. Ask for the root cause.
8. **E2E steps that prove nothing, or a unit test.** A step that would still pass if the code under test returned a default. (The `e2e-imports-lib` ratchet rule already catches a new step that imports the module under test instead of driving the real entry point.) The `test-audit` skill's authoring gate is the standard for steps. A new `test_*.py`, `*_test.py`, `*.test.*` or `*.spec.*` file, or a `tests/` folder, fails `no-unit-test-files`.
9. **A rule that should be a check.** The same review comment has appeared before. Ask for a lint rule, type, or e2e step through `/correct` instead of repeating it.

## Nits

Mark these `[nit]`. They never block a merge.

- Naming that makes a reader stop.
- A simpler equivalent exists in the same file.
- Prose in a skill or doc that an agent reading it cold would misread.
- A refusal or notice that says what failed but not the command that fixes it.

## Out of scope

- Formatting, import order, lint findings, types, and generated docs: CI's `lint` and `validate` jobs enforce them.
- Rewrites unrelated to the change.
