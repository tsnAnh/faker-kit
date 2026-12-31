# The external job contract

Contract version: 1

An opt-in execution policy for coding jobs that come from outside the owner's team. faker-kit is the provider: it keeps one durable record per job and refuses every write that is stale, replayed, fenced, unauthorized, or outside the owner's budget. The code is `hermes/lib/faker_kit_external.py` (`CONTRACT_VERSION`, `Lifecycle`, `owner_route_refusal`) and `hermes/lib/faker_kit_external_place.py`. `faker-kit external contract` prints the version, the states, the actions, the event types and the owner routes the code holds; the e2e step `external-job` fails when this page and that output differ.

A later Pal integration calls `faker-kit external <action> --payload <file|->` as a project bot and carries the chat and the requester's machine; faker-kit holds the policy. faker-kit writes no protocol code. The requester machine speaks the Agent Client Protocol through its maintained SDK (`agent-client-protocol`, a Python SDK, and the TypeScript package) in Pal, and what crosses into faker-kit is only the JSON below.

## Rules

- External jobs run only on the requester's machine and resources. An owner session never starts for one except a capped takeover.
- The policy is off until the owner writes `external-policy.json` in the kit home. Off, every action is refused and nothing is written. Ordinary owner jobs are not changed.
- Identity is bot, platform (`slack` or `discord`), workspace or guild, and sender. Every action checks the allowlist again, so removing an entry denies the next write.
- A job binds one project and its shared project repo (no personal repo or fork), the requester's device grant (`macos`, `windows` or `linux`; mobile is chat only), the origin event, the thread, the base commit, the criteria revision, a run, a sequence and a writer epoch.
- Every write carries the job's `rev`; a write against an older `rev` is refused. Events also carry `run` and `seq`; a sequence that is not exactly the next one is refused, so a replay and a stale writer both fail. A replayed `origin_event` and a replayed evidence id are refused.
- Writers are tokens shown once and stored as a hash. A transfer fences the old writer by changing the epoch and clearing its token.

## Policy file

`external-policy.json`, owner-written, read on every action.

| Field | Meaning |
|---|---|
| `version` | `1` |
| `enabled` | `true`. Anything else is off |
| `allow` | Entries of `bot`, `platform`, `workspace`, `sender` and `projects` |
| `eligible_providers` | Provider names a takeover may run on |
| `owner_cap_units` | The owner's hard cap in budget units. Missing or below 1 means no spend |
| `max_remainder_units` | The largest remainder that may transfer. Missing means none may |
| `owner_checkouts` | Paths a takeover directory must never overlap |

## Lifecycle

`submitted`, `offered`, `running`, `quota_exhausted`, `waiting_requester`, `transfer_eligible`, `waiting_owner`, `takeover_ready`, `takeover_running`, `awaiting_approval`, `approved`, `cancelled`.

| Action | Payload | Result |
|---|---|---|
| `submit` | `platform`, `workspace`, `sender`, `project`, `repo`, `origin_event`, `thread`, `base` (40 hex), `criteria_revision`, `criteria` (`id`, `core`, `units`) | `submitted` |
| `offer` | `id`, `rev`, `device` (`id`, `os`, `expires_at`, `local`), `repo_path`, `worktree_path` | `offered`; binds the paths |
| `accept` | `id`, `rev`, `platform`, `workspace`, `sender`, `device_id`, `task_digest` (64 hex) | `running`; returns `writer` once. The requester confirms the task on their machine |
| `event` | `id`, `run`, `seq`, `writer`, `type`, and `head`, `worktree_path`, `diff_sha256`, `evidence` as the type needs | see event types |
| `consent` | `id`, `rev`, `platform`, `workspace`, `sender`, `consent_id`, `scope` (exact head or patch digest), `granted` | records or revokes the requester's sharing consent |
| `assess` | `id`, `rev`, `criteria_revision`, `head` or `patch` (`sha256`, `base`), `results` (`id`, `status`), `diff_sha256` | the verdict below |
| `transfer` | `id`, `rev`, `provider` | `takeover_ready` and a one-time `takeover` token, or `waiting_owner` |
| `takeover` | `id`, `rev`, `token`, `workdir` | `takeover_running`; returns a new `writer` once |
| `charge` | `id`, `run`, `seq`, `writer`, `units` | records spend inside the reservation |
| `approve` | `id`, `rev`, `platform`, `workspace`, `sender`, `head`, `diff_sha256`, `epoch` | `approved` |
| `cancel` | `id`, `rev` | `cancelled`; fences writers and releases the unspent reservation |
| `show` | `id` | the job without secrets |
| `pr-gate` | `id` | `open_pr: true` only for an approved exact final diff |

Event types: `progress`, `head`, `quota_exhausted`, `final`, `resume`. `quota_exhausted` carries `evidence` (`kind` `quota_exhausted`, `id`, `observed_at` within the run) and is the only way to reach `assess`. `final` carries `head` and `diff_sha256` and moves the job to `awaiting_approval`.

## Assessment

An assessment is independent of the writer (a payload carrying a `writer` is refused), is of the exact head the writer last reported or of a patch with the requester's consent and the job's base, and gives every criterion `pass`, `fail` or `unknown`.

- All pass: `awaiting_approval`, and the requester reviews the diff.
- A core criterion not passing, or a remainder over `max_remainder_units`: `waiting_requester`.
- Only non-core criteria short and the remainder within the bound: `transfer_eligible`.

## Transfer and takeover

`transfer` revalidates the allowlist, the consent for the assessed head or patch, the provider and the bound, then reserves the remainder under `owner_cap_units` in `ledger.json` under one lock. Reservations of all jobs never add up to more than the cap. No cap or too small a cap leaves the job `waiting_owner` with nothing reserved. `takeover` consumes the single-use token and needs an empty directory that overlaps neither the requester's repo or worktree, an owner checkout, nor another takeover. `charge` past the reservation is refused and fences the takeover.

## Owner routes

A card with `External: <job id>`, a launch brief line `EXTERNAL-JOB: <job id>`, or an `--origin` inside the job's thread is refused on `launch`, `pickup`, `review`, `ci-repair`, `followup`, `steer`, `retry` and `verify`, including the landing verifier, which would start a cloud session on the owner's account. The one exception is one `launch` of a job in `takeover_ready`, and only while the owner cap still holds the job's reservation, the allowlist, the provider and the requester's consent all still pass, and the takeover has not launched before. A real launch marks the job `launched` under the lock with a claim of its own. Only that claim is released, and only when the failure provably happened before the request could reach the provider (the kit's own checkout, git or reference-image step failed, or the session process could not be run); a launch that lost the claim releases nothing, and any outcome after the process ran (a timeout, a silent exit, a non-zero exit with lost output, a trust prompt) or a T3 Code failure keeps the claim, so a takeover launches at most once; a launch of a job in `takeover_running`, or with no reservation under an enforceable cap, is refused as unmetered. A job that cannot be read is refused.

## Approval

The requester approves the exact final head and diff digest of the current epoch. An approval of an earlier diff or from before a takeover is refused, so a takeover needs a fresh approval, and `pr-gate` stays closed until then.

## Paths

Paths on the requester's machine are compared by identity, not text. For a local macOS or Windows device the comparison folds case, and a path that resolves to the same directory through a symlink or a case variant is the same place.

## Not covered

Live Slack, Discord, Windows, Linux and Pal behaviour. The transport and the proof that quota ran out are Pal's; faker-kit only accepts evidence from the current writer and never accepts the same evidence twice.
