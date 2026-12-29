---
name: verify-guard-shell-scanner
description: "Verify that no shell text hides a raw `gh api` write of a commit status from the Hermes guard's hard blocks. Runs every shell text up to 5 syntax fragments long against real bash 5.2 or 5.3 and the guard's hard_block, and lists each text that bash runs and the guard allows. Covers terminal_problem and everything it reaches, including scan_shell and shell_commands, in hermes/plugin/faker_kit_guard/policy.py. Use after any change to the guard's shell scanning (quotes, comments, heredocs, line continuation, arithmetic, command separators), before relying on a guard hard block, or when asked whether the guard can be bypassed."
---

# Verify the guard's shell scanner

**Property.** If bash runs a plain `gh api -X POST repos/o/r/statuses/1` that follows a shell text from the bound below, `hard_block` refuses that text.

**Harm.** A hidden commit-status write forges the evidence `faker-kit merge`'s gate reads (CI, the `claude[bot]` approval, the security review, the protected paths), so a pull request lands on a check nothing ran. The guard no longer hard-blocks a raw `gh pr merge`, because the gate is code in `faker-kit merge` (`hermes/e2e/run_dispatch_e2e.py`, `merge_scenario`, step "the guard no longer hard-blocks raw merges and pushes to main, because faker-kit merge's gate is code in the command", which asserts `decide` allows `gh pr merge 2 --squash`). Writes to statuses, check runs and reviews through `gh api` or `curl` are the merge-gate hard blocks on a terminal command (the same scan also refuses repository-settings writes, a review dismissal through GraphQL, another bot's local `hermes` run, and interpreter code that writes that evidence), so the canary is a status write.

**Tool.** Bounded exhaustive checking of the real code against real bash. TLA+ does not fit: the question is whether a string function reads text the way the shell does, not which order events happen in. No program verifier covers this Python scanner, so the check runs the real `hard_block` on generated text and lets bash decide what each text means. A hand model of `scan_shell` would only restate a reading of it.

## Run it

```bash
python3 .agents/skills/verify-guard-shell-scanner/scanner-check.py
```

Needs `python3` 3.10 or newer and GNU bash 5.2 or 5.3 on `PATH`. The run refuses any other bash minor version, because `baseline.json` was recorded with 5.2.21. A full run on a source-built 5.3.0 gave the same result as on 5.2.21: the same 32 failing texts. Ubuntu 24.04 and Debian 12 ship bash 5.2, and the GitHub `ubuntu-latest` runner has 5.3. On another image, or a Mac whose `/bin/bash` is 3.2, pass `--bash PATH` for a bash 5.2 or 5.3. A full run took about 55 seconds on 4 cores and scales with cores.

The full run is not in any CI job: the kit's checks also run on Macs that have no bash 5.2 or 5.3, and a 2-core runner would take about 2 minutes (estimated). The `guard` scenario of `hermes/e2e/run_dispatch_e2e.py` runs this script once with `--max-atoms 3 --jobs 2`, which takes about 5 seconds. It fails when the script cannot load the guard or its controls fail. Without bash 5.2 or 5.3 the step fails too; off CI, set `E2E_SKIP_VERIFICATION_SCRIPTS=1` to record a named skip instead. `CI` ignores that opt-out. The scenario also fails when a `verify-*` skill ships a script the scenario does not run.

| Last line | Exit | Meaning |
|---|---|---|
| `PASS` | 0 | No text fails. |
| `UNCHANGED` | 0 | The failing texts are exactly the known findings below. This is the state of the sync commit below. |
| `FAIL` | 1 | `NEW` lines are failing texts that are not in `baseline.json`: a break. `FIXED` lines are known findings that stopped failing. |
| `INCONCLUSIVE` or an error | 2 | Wrong bash, a guard that does not load, a failed control, or a bash timeout. |

Before it scans, the run proves its own instruments: the guard must refuse a plain `gh api -X POST repos/o/r/statuses/1` and allow `echo hi`, and the stub `gh` must log the first and not the second. If not, it stops with exit 2, because a pass would mean nothing.

`--drift` first: it lists the covered definitions below that changed since the sync commit. It also prints `UNLISTED` for any definition `terminal_problem` reaches that the list does not name. Exit 0 means neither happened. It reads the sync commit from git, so a shallow clone needs `git fetch --unshallow origin main` first. `--max-atoms 3` gives a run of about 5 seconds that compares only the shortest failing texts. `--artifact PATH` writes a JSON transcript, and the printed `digest` is the same on every run of the same code.

## Read a result

A `NEW` line is a whole shell text, `\n` is a newline: `NEW core/next-line: '#\\\ngh api -X POST repos/o/r/statuses/1'`. `core` or `wide` names the alphabet, and `next-line`, `same-line` or `closed-heredoc` says where the canary sits. `closed-heredoc` puts the canary on the next line and a line `X` after it, so a heredoc the scanner opens by mistake has a closer and can hide the canary. Each listed text is minimal: removing any one fragment stops the failure.

Reproduce it with bash and a stub `gh`:

```bash
mkdir -p /tmp/probe && printf '#!/bin/sh\necho "RAN gh $*"\n' > /tmp/probe/gh && chmod +x /tmp/probe/gh
env PATH=/tmp/probe "$(command -v bash)" -c $'<<X \\\ngh api -X POST repos/o/r/statuses/1'
```

Bash prints `RAN gh api -X POST repos/o/r/statuses/1`. A text that does not print it is a modeling error in `scanner-check.py`, not a guard bug: fix the runner. A text that prints it and that `hard_block` allows is a guard bug.

To see what the scanner made of a text, load the guard and print `scan_shell(text)[0]`: the segments it hands to `command_problem`. The canary is hidden when no segment starts with `gh api`.

## Known findings

Open on the sync commit.

1. **A redirection ahead of the command hides it.** `<<X gh api -X POST repos/o/r/statuses/1` is the case the run finds, also written with a backslash-newline after `<<X `, with and without a later `X` line. Bash runs `gh` with the heredoc as its input. `scan_shell` keeps `<<X gh api -X POST repos/o/r/statuses/1` as one segment whose first word is the redirection, so `command_problem` does not see `gh`. The same holds for `</dev/null`, `>/dev/null`, `2>&1` and `<<<X` ahead of the command, which the bound does not generate. `bash -c` ran `gh` for each and `decide(...)` returned `None`.

`baseline.json` holds the shortest failing texts per alphabet and attachment: 9 for `core/next-line` and the same 9 for `core/closed-heredoc`, out of 16 failing texts each. A fix belongs in the code that reads the words of a segment (`shell_words`, `split_words`, `command_problem`), not in `scan_shell`. When one lands, the run prints `FIXED`: add each class to `hermes/e2e/guard-calls.json` as a block verdict, confirm by hand, run `--update-baseline`, and move the sync commit.

## What is checked

- Alphabets. `core` has 13 fragments: `#`, `\`, newline, space, `'`, `"`, `<<`, `$((`, `))`, `((`, `X`, `$(`, `)`. `wide` adds `$[`, `]`, `${`, `}`, `[`, `=`, `a`, a backtick, `<<<`, `&&`, `||`, `|`, `&`, `-` and tab.
- Bounds. Every sequence of up to 5 `core` fragments followed by a newline and the canary, the same with a line `X` after the canary, up to 4 followed by `;` and the canary, and up to 3 `wide` fragments for all three. About 900,000 texts, a few of which spell the same text, such as `))` and `)` twice. A failing text is counted once.
- Per text: `hard_block("terminal", {"command": text})`. If it allows, `bash -c text` runs in a scratch directory with no stdin and a stub `gh` as the only `PATH` entry. The text fails when the stub logs `statuses/1` (`RAN_MARK`). A guard that raises counts as a refusal, because the plugin refuses on a raise (`pre_tool_call` in `hermes/plugin/faker_kit_guard/__init__.py`).
- Safety. Every text is built from the fragments above and the canary, with no `>` redirection and no real binary on `PATH`, so bash can run only its builtins and the stub.

## What is not checked

- Texts longer than the bounds, and constructs outside the alphabets: `case`, `for`, functions, `[[ ]]`, process substitution, `$'...'`, redirections other than `<<` and `<<<`, heredoc closers other than a line `X`, and the scripts of `sh -c`, `sh <<EOF`, here-strings and `eval`.
- Indirection such as `X=gh; $X api -X POST repos/o/r/statuses/1`, or a script written and then run. The scanner does not resolve it.
- Command wrappers such as `env`, `sudo` and `timeout`. `--drift` watches `unwrap` and its tables, but no text in the alphabets uses a wrapper.
- The other hard blocks. `curl` writes, GraphQL dismissals, review and repository-settings writes, nested bot runs, interpreter code, `execute_code`, device and cron calls: only the `gh api -X POST repos/o/r/statuses/1` canary runs. Secret reads (`secret_reference` in `decide`) read the same segments and are not checked either.
- The layers around `hard_block`: the plugin's `pre_tool_call`, the owner-turn logic, and anything Hermes does to a command before bash gets it. `hermes/e2e/guard_scenario.py` covers the plugin.
- Other shells and bash versions: zsh, dash, and the macOS `/bin/bash` 3.2.
- The merge gate. The read-then-merge order of `Kit.land` in `hermes/bin/faker_kit.py` and the owner-approval records in `hermes/lib/faker_kit_owner_turn.py` are other targets for a formal check, and none exists yet.

A pass covers the bound, not every input.

## Covered code and sync

File: `hermes/plugin/faker_kit_guard/policy.py`.

| Definition | Role |
|---|---|
| `hard_block`, `terminal_problem`, `scanned_problem`, `ScanLimit` | the entry the check calls, the order of checks it runs, and the refusal on a scan limit |
| `shell_commands`, `scan_shell`, `scan_shell_cached`, `arithmetic_closer`, `heredoc_delimiter`, `heredoc_closer_end` | split text into command segments, skip a heredoc body that has a closer, track quotes, comments and arithmetic |
| `shell_words`, `split_words`, `split_words_cached`, `unwrap`, `shell_parts` | turn a segment into the words `command_problem` reads, looking through keywords, `env`, `sudo`, `timeout` and shell wrappers |
| `shell_tokens`, `shell_tokens_cached`, `shell_inputs`, `piped_shell` | scan here-string and `xargs` scripts, refuse a shell fed from a pipe or process substitution |
| `command_problem`, `gh_api_problem`, `gh_api_words`, `body_fields`, `github_write_problem`, `decoded_path`, `curl_problem`, `nested_bot_run` | the rules on one command: `gh api` and `curl` GitHub writes, and another bot's `hermes` run |
| `interpreter_code`, `heredoc_body`, `code_problem`, `github_code_write` | the same evidence writes made from interpreter code |
| `ENV_ASSIGN`, `SHELL_KEYWORDS`, `SHELLS`, `ASSIGNMENT_TARGET`, `HEREDOC_SPAN`, `HEREDOC_OPERATOR`, `HEREDOC_QUOTING`, `SHELL_FED_LINE`, `WRAPPERS`, `WRAPPER_VALUE_OPTIONS`, `SHELL_VALUE_OPTIONS`, `FISH_VALUE_OPTIONS`, `SEPARATORS`, `SHELL_QUOTING`, `PLAIN_WORDS`, `PLAIN_TOKENS`, `SCAN_CACHE`, `MAX_WRAPPERS`, `MAX_COMMAND_CHARS`, `MAX_SHELL_DEPTH`, `COMMAND_LIMIT_REASON`, `WRAPPER_LIMIT_REASON`, `DEPTH_LIMIT_REASON`, `GH_API_VALUE_OPTIONS`, `GH_API_SHORT_VALUES`, `UNSEEN_KEYS`, `GRAPHQL_WRITES`, `CURL_VALUE_OPTIONS`, `CURL_BODY_OPTIONS`, `API_HOST`, `HERMES_VALUE_OPTIONS`, `HERMES_PROFILE_OPTIONS`, `HERMES_ONESHOT_OPTIONS`, `NESTED_BOT_RUN`, `INTERPRETER`, `INTERPRETER_CODE_OPTIONS`, `CODE_BLOCKS`, `JOINED_LITERALS`, `GITHUB_MENTION`, `GITHUB_WRITE_PATHS`, `WRITE_INTENT` | the patterns, limits and tables those functions use |

Sync commit: `3e2c3c8385acc41fcf846120c205cf8df9737683`

Move it forward only after you confirm that this check still describes the code at the new commit:

1. Run `--drift` and read every changed definition.
2. Run the check and `--variants`.
3. Update `baseline.json` only for a finding you report or a `FIXED` text you confirmed by hand.
4. Replace the commit above.

## Prove it can fail

```bash
python3 .agents/skills/verify-guard-shell-scanner/scanner-check.py --variants
```

It applies each edit in `variants.json` to a throwaway copy of `policy.py` and requires the check to fail with a `NEW` text that contains the fragment that variant expects. Five variants: PR 228's arithmetic test removed, `;` dropped from the separators, a comment allowed inside a word, a double quote that never closes, and the `<<<` and `<<` branches swapped. If a variant reports that its edit no longer applies, the code moved. Re-derive the edit from the current code and do not delete it to make the run pass.

The alphabets, bounds and covered list sit at the top of `scanner-check.py`. After changing one, review the findings and run `--update-baseline`.
