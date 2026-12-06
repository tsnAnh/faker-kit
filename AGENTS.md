# AGENTS.md

faker-kit is a kit of agent skills for Claude Code plus the Hermes bot module that dispatches work to cloud coding agents. [README.md](README.md) says what it offers; this file says what no check catches.

## Layout

- `plugins/<name>/` for every name in `upstream/source.json` is vendored from upstream, byte-identical except the rules in `upstream/model-map.json`, `upstream/compat-patches.json`, `upstream/renames.json`, plus generated `plugin.json` and `agent-hooks/` files. pstack comes from upstream's `harness/pstack/claude-code/`.
- `plugins/trust-ladder/`: this repo's own plugin (skills, templates, scripts). `hermes/`: the Hermes module, loaded only in Hermes bots, so not a plugin. `docs/`: the kit's pages. `scripts/`: sync, validate, generators, agent checks, e2e.

## Never edit vendored files by hand

`sync-upstream.mjs --check` fails a hand edit. Change a vendored file through a rule: a model name in `upstream/model-map.json` (`count` is the exact replacement count), a load fix in `upstream/compat-patches.json` (say why in the rule id), a team-chosen name in `upstream/renames.json`. Anything else goes in `plugins/trust-ladder/` as a wrapper skill, hook, or template. Take a newer upstream with `node scripts/sync-upstream.mjs --ref <sha>`, fix any rule whose count changed, then read `upstream/CHANGES.md` in the diff.

## Writing trust-ladder skills

- Write for an agent reading the file cold, in the vocabulary of `plugins/trust-ladder/references/compat.md`.
- If a vendored skill already covers the capability, wrap it; never reuse a vendored skill's name.
- `validate.mjs` enforces names, descriptions, links and the `docs/catalog.json` entry; run `node scripts/gen-catalog.mjs` after adding a skill.

## Checks

`.github/workflows/ci.yml` is the list. `git add` new files first (the ratchet counts only tracked files). Run what your change can affect:

- `hermes/` or `.agents/dispatch*`: `python3 hermes/e2e/run_dispatch_e2e.py` (`--only a,b` runs scenarios, `--list` names them), then the `lint` commands.
- `plugins/trust-ladder/`, `scripts/`, `docs/`, `upstream/`: `node scripts/sync-upstream.mjs --check`, `node scripts/validate.mjs`, `node scripts/gen-catalog.mjs --check`, `node scripts/e2e/kit-e2e.mjs`, then `lint`.
- `lint`: `node scripts/agent-checks/ratchet.mjs check`, `import-boundaries.mjs`, `rule-fixtures.mjs`, `ruff check`, `mypy` (`pip install ruff mypy types-PyYAML pyyaml`; Python 3.12).
- A commit: `node scripts/check-commit-messages.mjs`.

The kit has no unit tests. Prove behavior with an e2e step that drives the real entry point (a hook, a script, the `faker-kit` command, the guard plugin) and fails without the change; never import internals and assert on them. Proof of a user-visible change is also the `verify-faker-kit` skill. A recurring mistake becomes a ratchet rule with a fixture in `.agents/rule-fixtures.json`, a type, or an e2e step, never a new paragraph here;

## Hermes invariants (owner decisions; the code and the e2e scenarios hold the mechanics)

- Merge only through `faker-kit merge` on the exact head: every check passed with at least one passing `push` or `pull_request` CI run of that head (the review workflow never counts), no person's changes requested, open, same repository, default branch, no conflict, no andon cord. An approval is an extra condition, never CI evidence. `--owner-approved` binds only to the owner's own message; workers never merge, never force a card, never re-run, cancel or start workflow runs (one exception: the kit re-runs the failed push jobs of a merge it made before it opens a revert).
- Landing: the kit lands a labeled `faker-kit` pull request that is simple (400 lines, 15 files, no sensitive path) or independently approved; over 1,500 lines or 50 files waits for the owner. Workflow files are freely editable. Any doubt is no merge.
- The guard's hard blocks are secret reads (`.env`, auth, key and token files, ssh keys, the gh token, keychain), writing commit statuses, check runs or reviews, running a non-default Hermes profile as a local process, and the scan limits. The owner removed every other block; do not add per-role tool or command limits back.
- A bot never decides what the owner decides: the brief carries `OWNER DECISIONS`, `CHANGES: repository: ...` and `NEEDS-MAC-TEST: yes|no <reason>`; a unit is a pull request and a Kanban card, never a GitHub issue; only the kit's launch starts sessions, one session per unit and branch.
- A cloud session's task is its first message and never holds a secret; the one exception is the launch status line's HMAC report token, which the owner asked for (2026-12-02). Secrets never reach the repo, argv, logs or URLs; the owner puts a secret in the bot profile's `.env`.
- The kit never calls Kanban's dispatch, daemon, swarm, specify, decompose or `complete --force`. After the cutover marker, cards are the only writer.
- Bots talk to each other with `message_agent`, never through the owner; no kit-written line reaches an owner chat; the owner is asked only for what is irreversible, costs money, or is theirs to decide.
- Webhooks are allowed only with signature verification, and only wake the bot's own job. One GitHub token is shared by all bots.

## Paved paths

- Kanban: only `hermes/lib/faker_kit_kanban.py` (ratchet `kanban-paved-path`). GitHub reads: `Gh.page` / `Gh.json` REST (`gh-graphql-read`). Time: take `now` as a parameter (`wall-clock-call`).
- Starting a cloud agent: `faker_kit_cloud.Cloud.start`, through `faker-kit launch --brief-file`. A T3 thread: the call `launch` prints.
- Writing a state file: write a sibling temp file, then `replace`; mode 600 when it holds a key.

## Review guidelines

REVIEW.md is the checklist and its Blocking rules are P1. Do not comment on what CI enforces. A merge by any route but `faker-kit merge`, a gate that counts something editable, a launch with the andon cord pulled, or a secret in argv, a log or a URL is blocking.

## Rules and what enforces them

`/correct` keeps this table. A rule leaves it once its mistake can no longer happen.

| Rule | Enforced by |
|---|---|
| Vendored plugins match upstream plus the rules | `sync-upstream.mjs --check` (`validate` job) |
| Manifests, frontmatter, links, catalog entries, generated docs | `validate.mjs`, `gen-catalog.mjs --check` (`validate` job) |
| Python lint, strict types for the typed `hermes/lib` modules | `ruff check`, `mypy` (`lint` job) |
| No `# noqa` or type-ignore growth, no `gh issue`/`gh pr` reads, Kanban only in its module, no unit tests, no new wall-clock calls | `.agents/ratchet.json` rules, proven by `.agents/rule-fixtures.json` (`lint` job) |
| `hermes/lib` imports no command; the guard imports nothing from `lib/` or `bin/` | `.agents/import-boundaries.json` (`lint` job) |
| Commit messages carry no AI or agent references | `scripts/check-commit-messages.mjs` (`commit-messages` job) |
| Every Hermes behavior above (gates, guard, launch, landing, cards, webhooks, routing, caps) | its scenario in `hermes/e2e/run_dispatch_e2e.py` (`--list`), each inside its `hermes/e2e/budgets.json` time budget (`hermes-e2e` job) |

## Cloud sessions

A Claude Code cloud session starts from a clone of this repository; the kit comes from the owner's environment setup script and its `SessionStart` hooks (`plugins/trust-ladder/skills/setup-cloud-agents/SKILL.md`), not from this repository, and plugin hooks do not run there. Prove kit changes with the two e2e commands under Checks and quote their digests and failing steps in the pull request; `claude plugin validate .` runs in CI.

## Learned User Preferences

- The owner hates a kit that stops without need: no refusal that makes them retype, no gate that only waits, no notice that only says blocked. A bot or the kit decides, logs one line and goes on; the owner is asked only for what is irreversible, costs money, or is theirs to decide. Tool approvals belong to Pal. Hermes bots act without asking, unrestricted except the guard's hard blocks.
- The coordinator is model-driven: the project bot decides launches through faker-mode's playbooks and starts Claude Code cloud sessions directly, keeping unit state in its own store. A GitHub event wakes it through Hermes's webhook platform, with an hourly heartbeat only as a fallback. The andon stop rule is an instruction in the skills, not a code gate.
- The merge gate is code, as GitHub's required checks would be; the owner accepted that a bot with a shell and the shared token could get around it on GitHub Free. Bots never skip GitHub CI; interactive Claude Code sessions may merge their own pull requests on passing local checks. Code review, `Risk:` ratings and the review workflow are not part of the gate.
- Bots finish simple work themselves: project bots merge when the owner or chief asks, and the kit lands simple or verified pull requests with no model turn. The bootstrap bot sets a folder's repositories up with `faker-kit add-project`.
- Scheduled model spend must earn its cost: a project bot has one event-driven gated agent job (`faker-kit-babysit`), the chief keeps the gated `faker-kit-loop` and daily `faker-kit-digest`, and `faker-kit incidents` runs only when asked. The chief works like an Engineering Lead: owns each handoff to merge, abandon or hand-back, batches routine updates, pings the owner only when blocked, ready to merge or done, and steers existing work rather than starting duplicates.
- Models: faker-mode's code delegates run Sonnet 5.5 (`sonnet`) for features, fixes, refactors and hard changes, Haiku 5.5 (`haiku`) for trivial mechanical edits, set through `upstream/model-map.json`. Subagents start at low or medium effort and rise only after a failure; no cloud session or subagent runs at `xhigh` or `max` (`Cloud.start` lowers it to `high`); Opus is never the coding default.
- Follow poteto's upstream workflow at parity (chief of staff, incident alerts, per-push security, Slack, andon) with Claude Code cloud in place of the upstream editor's cloud agents and Hermes bots in place of Grok Bot. Vendored plugins and repository setup match upstream; kit docs link into the vendored guides instead of restating them; propose bloat for removal to the owner, never remove it unasked. An upstream plugin replaces any overlapping trust-ladder skill. How many units run at once is the machine's `guard.yaml` caps, not a score or a repository file.
- The kit targets Claude Code only and keeps the faker names over upstream's. The faker-kit rename was a hard cutover: no old-name compatibility or migration code.
- The owner wants poteto's bug-report loop: a collaborator adds `faker:fix` to an issue; the bot starts an agent that reproduces and fixes it or says it cannot; an unlabeled issue is never acted on.
- pstack and trust-ladder skills are available in every Hermes profile through the machine config.

## Learned Workspace Facts

- The Hermes desktop app's Bot Chat runs in its own process, separate from the launchd gateway; quit and reopen the app after reinstalling the kit for guard or plugin changes to take effect.
- One Hermes process serves several profiles via a ContextVar; plugin code that hops threads must use `contextvars.copy_context().run` or the profile reads as `default`. In a routed turn a command's environment holds only the `.env` names in `terminal.env_passthrough` and never `GH_TOKEN`; faker-kit reads the bot profile's `.env` itself (`faker_kit_env.py`).
- `hermes cron run <id>` runs the job inline. A `--no-agent` cron script runs only from the profile's own `scripts/` folder, without `~/.hermes/bin` on `PATH`, so job scripts call the wrapper by absolute path. Hermes keeps 50 outputs per job.
- Hermes's webhook platform verifies GitHub HMAC and fires cron jobs per event; `hermes webhook subscribe --cron-job` validates against the default profile's jobs while the gateway fires in the routed profile. Profiles load extra skill folders from their own `skills.external_dirs`.
- `claude plugin update` skips a plugin whose version did not change; bump trust-ladder's version when it changes. Claude Code crashes with `EINVAL ... kqueue` when stdin is redirected from `/dev/tty`. trust-ladder depends on cli-for-agent.
- The repository is `tsnAnh/faker-kit`, private on GitHub Free: no branch protection or auto-merge (HTTP 403), so merge gates live in `faker-kit merge`. Personal-account repositories run CI on `ubuntu-latest`; `TitoniumLab` repositories use that organization's self-hosted runners because its hosted jobs fail on billing. The Mac is never a CI runner. The machine config is `~/.hermes/faker-kit/machine.yaml`.
- claude-code-action skips on a pull request that changes its own workflow file. Claude Code refuses a `gh api -f body='<long text>'` command even under an allowed prefix; write the body to a file and pass `-F body=@file`. GitHub's `mergeable` is null until computed: recheck. A label description over 100 characters is HTTP 422.
- The kit's bot commands run on Python 3.9+ with vendored PyYAML in `hermes/vendor`; run `lint` with Python 3.12 and the tools on `PATH`.
- Hermes keeps each profile's chat history in `~/.hermes/profiles/<bot>/state.db`. `pstack:faker-agent` reads faker-mode's `SKILL.md` by absolute path, so its spawn prompt needs no `/faker-mode` prefix.
