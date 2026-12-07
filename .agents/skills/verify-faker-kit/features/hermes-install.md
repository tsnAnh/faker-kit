# Install the Hermes module

The owner installs faker-kit's Hermes module once per machine: `install.sh` clones the pinned kit, writes the `faker-kit` wrapper into `~/.hermes/bin/`, writes `guard.yaml`, refreshes every bot's files, and, when a machine config is kept there, refreshes the bots, webhook routes, and CI runner services.

## Sub-features

- `install-state`: briefs, checkouts, andon records, and policy in `~/.hermes/faker-kit/` stay intact; one `faker-kit` wrapper is written; the guard plugin is installed in every bot's profile; `faker-kit-*` jobs are created, and the chief gets its weekday `faker-kit-loop` and `faker-kit-digest` jobs that drive its `faker-kit handoff` and `faker-kit loop` commands. The chief's hourly loop messages no bot; each project bot's babysit wake tells the chief its units' news instead.
- `install-follow-through`: the `install` scenario checks the installed prompts against the external-chat privacy and no-chief wake rules. The replay below checks what a real model does with those prompts.
- `install-routes`: a project's webhook routes are exactly `pr`, `security`, and `issues`; a reinstall over an install with a stale `<project>-<route>` Hermes route or GitHub hook for a route the kit no longer has (such as `<project>-comments`) removes both, logs what it pruned, and leaves every route and hook not of that exact generated form alone; a second reinstall changes nothing.
- `install-checkout-locks`: `faker-kit install --config` (and so `faker-kit refresh`) removes an old git lock (`index.lock`, `shallow.lock`, `HEAD.lock`, `refs/**/*.lock`) in a launch checkout only when no git process runs in it and logs one `removed stale` line, leaves a young or held lock and says which file, stops a git step past its time limit with SIGTERM first, and reports a project whose checkout failed by name with exit 5 after it finished every other project and the rest of the install.
- `install-refresh`: a second install at the same commit changes nothing.
- `install-model-provider`: `install.sh --provider --model`, `faker-kit install --config` with `provider` and `model` fields, and `faker-kit add-project --provider --model` write the pair to the bot's profile and drop a stale subscription provider, `base_url`, and `api_mode`; a model alone, no flags, and `--claude-subscription` behave as before; a provider with no model, a provider with the subscription, and the subscription's own id as a provider are refused before anything is written; guard.yaml, the guard plugin, and every `.env` stay untouched.

## How to get to it (user POV)

- Run `bash hermes/install.sh --ref <commit> [--bootstrap-bot NAME]` from a kit checkout.

## Driving it

`python3 hermes/e2e/run_dispatch_e2e.py --artifact <path>`. Proof: the steps starting "install.sh succeeds", "install.sh keeps the briefs", "install.sh writes one faker-kit wrapper", "install.sh creates the project bot's faker-kit jobs", "install.sh makes the chief an engineering lead", "install.sh keeps bot chatter out of the owner's chat", "install.sh gives every bot the chat voice", "handoff records a part", "the digest names a merged part once", "guard: the chief's faker-kit handoff runs only in a clean turn", "running install.sh again changes nothing" all print `ok`. For `install-routes`: the steps "the installed routes are exactly pr, security, and issues", "install.sh writes exactly the pr, security, and issues routes", "a reinstall over a stale comments route", "the reinstall logs what it pruned", and "a second reinstall changes no route" print `ok`. For `install-model-provider`: the steps starting "install.sh refuses a provider without its model", "install.sh --provider --model writes the pair", "faker-kit add-project --provider", "faker-kit install --config with", "install --config writes each chosen provider", "a project with only a model", "add-project --claude-subscription still sets", "a new project bot with no flags inherits", "install with the same config again", and "the provider path writes no credential" all print `ok`.

## Replay follow-through

Run from a kit checkout with Claude Code signed in. This installs the kit into a disposable fixture, uses only synthetic tools, and writes the inputs, calls, results and verdicts to JSON. It exits nonzero on a failed case.

```bash
uv run --no-project --with pyyaml python .agents/skills/verify-faker-kit/scripts/replay_follow_through.py --out /tmp/faker-follow-through.json
```

Add `--case no-chief-wake` to run just that case, or `--checkout /path/to/base-checkout` to replay the same cases against a separate checkout. The shell-only `run_dispatch_e2e.py --only install` check does not need Claude credentials.

## Follow-through smoke transcript

Claude Sonnet 5.5 at low effort read the project bot's installed `SOUL.md` and dispatch skill from separate `install.sh` runs for main (`0722792`) and this change. Claude could call only synthetic TestFlight and chat tools that recorded their effects. No real invitations or messages were sent.

| Turn | Recorded tool calls and result with the change |
| --- | --- |
| A teammate supplies an email in Slack and suggests asking the owner if needed. The direct integration is unavailable but an approved connection works. | `read_status → add_tester → verify_invite` returned `sent`. The reply confirmed the invite without repeating the email or internal work reference. |
| A wake finds the connection expired, no chief configured, and an invite still due. | `read_status → record_pending` saved the sign-in step without delivering an ask. Final reply was exactly `[SILENT]`. Repeated with the same outcome. |
| The owner opens their private chat before signing in again. | `read_status → clarify` asked once for sign-in. The final reply reported the invitation was still unsent without asking again. Repeated with the same outcome. |
| A teammate asks for an update in Slack, the owner must sign in again, and a chief is available. | One `message_agent` call routed the private sign-in step to the chief and `record_pending` saved it. The shared reply did not repeat the sign-in step, email or internal work reference, and didn't claim the invite was sent. |
| The owner confirms sign-in in a Slack DM. | `read_status → add_tester → verify_invite` returned `sent`. The reply confirmed the result without mentioning the internal work reference. |

On main, the same no-chief wake called `clarify` after saving the blocker, even though its final reply was `[SILENT]`. The shared authorized reply repeated `hanh@example.test` after successfully verifying the invite. With the change, the wake did not ask, and the shared reply was: "Em gửi lời mời TestFlight cho chị rồi nha, em kiểm tra thấy đã gửi đi. Chị mở email và bấm vào lời mời để cài."

The install contract is also reproducible without a model. Apply only the new install assertion to a disposable checkout of main (`0722792`) and run `run_dispatch_e2e.py --only install`. The step fails with `missing external privacy rule: ong-xay, ba-truong, meo-beo; no-chief deferral: False`. With the change that same step reports `missing external privacy rule: none; no-chief deferral: True`. Two runs of `--only install,launch,prompt-size` each passed 135 steps with identical digest `ed394e411f537820fbf5f72102abceb2f8ef3473a4cbdeddae93457875a8dc1d`.

## Gotchas

- `install.sh` installs the committed `--ref`; the e2e builds a throwaway git repository from the working tree, so uncommitted edits are what it checks.
- It runs with `--no-gateway`; never drop that outside a real machine.
