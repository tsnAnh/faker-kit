from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING

from guard_scenario import Host, action, blocked
from kanban_scenario import BOT, CHIEF, PROJECT, Board, json_of, ledger
from requirements_packet_scenario import CHANGE
from t3code_scenario import LAUNCH, SHOP_PROJECT, claude_calls, dispatch, records

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

INSTANCE, MODEL = "claude_a_nhat", "claude-opus-5-5"
SELECTION = {"instanceId": INSTANCE, "model": MODEL, "options": [{"id": "effort", "value": "high"}]}
EXACT = ("--instance", INSTANCE, "--model", MODEL, "--effort", "high")
BRANCH = "claude/duet-x1"
REVIEW = f"Review PaI Duet's change.\nDELIVERABLE: review\nREVIEW-REF: {BRANCH}\n"
CODING_RULES = ("Label rule:", "Closing summary rule:", "CI rule:", "Faker-mode rule:", "Reuse before build:", "Scope rule:", "Status rule:")


def review_scenario(run: Run) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    run.update_gh(lambda state: state.update(pulls=[]))
    run.clock = time.time()
    board = Board(run)
    ledger(run)
    host = Host(run.root, run.step, run.verdicts.append)
    host.skills(False)
    host.load()
    guard = run.team / "guard.yaml"
    guard.write_text(guard.read_text() + "\nmax_in_flight_t3code: 20\n")
    dispatch(run, {"t3code": {"project": SHOP_PROJECT}})

    def project(*argv: str, stdin: bytes | None = None) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, **({"stdin": stdin} if stdin is not None else {}))

    def card(unit: str) -> dict:
        return board.by_key()[f"faker-kit:{PROJECT}:{unit}"]

    def field(unit: str, name: str) -> str:
        return next((line.partition(": ")[2] for line in card(unit)["body"].splitlines() if line.startswith(f"{name}: ")), "")

    def add(unit: str, *extra: str) -> None:
        code, _, err = project("loop", "unit", unit, "--title", f"Visitors see {unit}", *extra)
        assert code == 0, err

    def launch(unit: str, text: str, *flags: str) -> tuple[int, str, str]:
        brief = run.brief(f"{unit}.md", text, decided=False, routed=False)
        return project("launch", "--brief-file", str(brief), *flags)

    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
    for unit in ("writer", "coding-unit"):
        add(unit)
    for unit in ("duet-review", "plain-review", "refused-review", "signed-out-review"):
        add(unit, "--review")
    writer = launch("writer", f"/faker-mode\n\nGOAL: change {BRANCH}.\nCHANGES: repository: the duet change\nNEEDS-MAC-TEST: no python\nOn branch {BRANCH}.\n")
    assert writer[0] == 0, writer[2]
    writer_before, sessions, gh_before = card("writer")["body"], claude_calls(run), run.gh_log.read_text()

    code, out, err = launch("duet-review", REVIEW, *EXACT)
    printed = json.loads(out) if code == 0 else {}
    args = printed.get("call", {}).get("args", {})
    message = args.get("message", "")
    run.step("review launch: a DELIVERABLE: review brief with no CHANGES, OWNER DECISIONS or NEEDS-MAC-TEST line prints one T3 call with the requested instance, model and effort, "
             "plan and approval-required modes and a fresh worktree of the reviewed branch, and starts no cloud session",
             code == 0 and printed["call"]["tool"] == LAUNCH and args.get("modelSelection") == SELECTION and args.get("runtimeMode") == "approval-required"
             and args.get("interactionMode") == "plan" and args.get("workspaceStrategy") == {"type": "worktree", "baseRef": f"origin/{BRANCH}", "startFromOrigin": True}
             and printed.get("model") == f"{INSTANCE}/{MODEL}" and printed.get("effort") == "high" and claude_calls(run) == sessions, err or out[:400])
    run.step("review launch: the message is a read-only rule with no pull request, push, status or faker-mode coding instruction, and the hand-off returns findings, never a pull request",
             "Review rule: this unit is a read-only review" in message and not message.startswith("/faker-mode") and not any(rule in message for rule in CODING_RULES)
             and "never a pull request" in printed.get("handoff", ""), message[-500:])
    wrote = [line for line in run.gh_log.read_text()[len(gh_before):].splitlines() if "-X" in line or "clone" in line]
    run.step("review ownership: the review claims only its own card as Ops: review, writes no branch or path, leaves the running writer of that branch untouched and writes nothing to GitHub",
             field("duet-review", "Ops") == "review" and field("duet-review", "Writes") == "" and field("duet-review", "Touches") == "" and card("writer")["body"] == writer_before
             and not wrote, json.dumps([card("duet-review")["body"], wrote])[:500])

    variants = {
        "full access": {**args, "runtimeMode": "full-access"},
        "default interaction": {**args, "interactionMode": "default"},
        "no modes": {k: v for k, v in args.items() if k not in ("runtimeMode", "interactionMode")},
        "no effort": {**args, "modelSelection": {"instanceId": INSTANCE, "model": MODEL}},
        "another instance": {**args, "modelSelection": {**SELECTION, "instanceId": "claudeAgent"}},
    }
    wrong = [name for name, changed in variants.items() if not blocked(host.tool(LAUNCH, changed, BOT, host.sid(), "t1", f"a review launch with {name}"), "differs from the prepared launch")]
    foreign = host.tool(LAUNCH, args, "ong-xay", host.sid(), "t1", "a review launch by another bot")
    exact = host.tool(LAUNCH, args, BOT, host.sid(), "t1", "the review launch as printed")
    again = host.tool(LAUNCH, args, BOT, host.sid(), "t1", "the review launch a second time")
    run.step("review guard: the prepared review call passes once, from its own bot only, and any weaker mode, dropped effort or other instance is refused",
             not wrong and blocked(foreign, "no prepared launch") and exact is None and blocked(again, "already used"), f"{wrong}, {action(foreign)}, {action(exact)}, {action(again)}")

    modes = {"runtimeMode": "approval-required", "interactionMode": "plan"}
    thread = {"threadId": "t-9", "providerInstanceId": INSTANCE, "model": MODEL, **modes}
    ran = {"ordinal": 1, "providerInstanceId": INSTANCE, "model": MODEL, "executedModel": MODEL}

    def verify(unit: str, seen: dict | None = None, run_seen: dict | None = None) -> tuple[int, dict, str]:
        body = {"thread": seen or thread, "recentRuns": [run_seen or ran], "items": []}
        code, out, err = project("session", "verify", unit, stdin=json.dumps(body).encode())
        return code, json.loads(out) if code == 0 else {}, err

    full = verify("duet-review")
    run.step("review verify: with instance, executed model and both modes read back, only effort is unproven, so the run is reported not verified for effort and nothing else",
             full[0] == 0 and full[1].get("status") == "not_verified" and full[1].get("unverified") == ["effort"]
             and {k for k, v in full[1]["fields"].items() if v == "verified"} == {"backend", "instance", "model", "runtimeMode", "interactionMode"}, json.dumps(full)[:400])
    missing = {
        "model": verify("duet-review", run_seen={k: v for k, v in ran.items() if k != "executedModel"}),
        "instance": verify("duet-review", seen={k: v for k, v in thread.items() if k != "providerInstanceId"}),
        "runtimeMode": verify("duet-review", seen={k: v for k, v in thread.items() if k != "runtimeMode"}),
        "interactionMode": verify("duet-review", seen={k: v for k, v in thread.items() if k != "interactionMode"}),
    }
    run.step("review verify: evidence missing from the thread read is named as unverified and never counts as success",
             all(r[0] == 0 and r[1].get("status") == "not_verified" and name in r[1].get("unverified", []) for name, r in missing.items()),
             json.dumps({k: v[1].get("unverified") for k, v in missing.items()}))
    differs = {
        "executed model": verify("duet-review", run_seen={**ran, "executedModel": "claude-sonnet-5-5"}),
        "instance": verify("duet-review", seen={**thread, "providerInstanceId": "claudeAgent"}),
        "run instance": verify("duet-review", run_seen={**ran, "providerInstanceId": "claudeAgent"}),
        "runtime mode": verify("duet-review", seen={**thread, "runtimeMode": "full-access"}),
        "interaction mode": verify("duet-review", seen={**thread, "interactionMode": "default"}),
    }
    run.step("review verify: another executed model, instance or mode fails the run and says to interrupt it",
             all(r[0] == 1 and "FAILED" in r[2] and "t3_thread_interrupt" in r[2] for r in differs.values()), json.dumps({k: v[2][:90] for k, v in differs.items()}))

    plain = launch("plain-review", REVIEW + "NEEDS-MAC-TEST: no docs only\n", "--instance", INSTANCE, "--model", MODEL)
    proven = verify("plain-review")
    run.step("review verify: a review with no effort asked sends no effort option, runs on T3 whatever the NEEDS-MAC-TEST line says, and is verified when every field reads back",
             plain[0] == 0 and json_of(plain)["call"]["args"]["modelSelection"] == {"instanceId": INSTANCE, "model": MODEL} and claude_calls(run) == sessions
             and proven[1].get("status") == "verified", plain[2] or json.dumps(proven)[:300])

    kept = len(records(run, BOT))
    refusals = {
        "an effort T3 Claude has no name for": launch("refused-review", REVIEW, "--effort", "ultra"),
        "a model with no verified slug": launch("refused-review", REVIEW, "--model", "haiku"),
        "a model of another provider": launch("refused-review", REVIEW, "--model", "gpt-5"),
        "an instance that is not an id": launch("refused-review", REVIEW, "--instance", "Claude a Nhat"),
        "a repository change": launch("refused-review", REVIEW + "CHANGES: repository: fix it too\n"),
        "a branch that climbs": launch("refused-review", "DELIVERABLE: review\nREVIEW-REF: ../main\n"),
        "a unit with no card": launch("unknown-review", REVIEW),
        "a coding unit's card": launch("coding-unit", REVIEW),
        "an instance on the cloud": launch("refused-review", "/faker-mode\n\nGOAL: x.\nCHANGES: repository: x\nNEEDS-MAC-TEST: no x\n", "--instance", INSTANCE),
    }
    run.step("review refusals: an unsupported selection, a declared change, a bad branch, a missing card and a T3 instance on the cloud all refuse with no fallback, no prepared launch and no claim",
             all(r[0] == 1 for r in refusals.values()) and len(records(run, BOT)) == kept and claude_calls(run) == sessions and card("refused-review")["status"] == "ready",
             json.dumps({k: v[2].strip()[:90] for k, v in refusals.items()}))

    token = run.hermes / "mcp-tokens" / "t3code.json"
    token.parent.mkdir(exist_ok=True)
    token.write_text(json.dumps({"expires_at": run.clock - 60}))
    held = len(records(run, BOT))
    ended = launch("signed-out-review", REVIEW, *EXACT)
    waiting = (card("signed-out-review")["status"], field("signed-out-review", "Launch-failed"), len(records(run, BOT)))
    token.write_text(json.dumps({"expires_at": run.clock + 86400}))
    renewed = launch("signed-out-review", REVIEW, *EXACT)
    token.unlink()
    run.step("review sign-in: while the bots' sign-in to T3 Code has ended, a review launch prints no call and its card waits, and after the owner signs in the same launch prints the exact selection",
             ended[0] == 1 and "sign-in to T3 Code ended on" in ended[2] and waiting[0] == "ready" and "Apps, T3 Code" in waiting[1] and waiting[2] == held
             and renewed[0] == 0 and json_of(renewed)["call"]["args"]["modelSelection"] == SELECTION and claude_calls(run) == sessions,
             json.dumps([ended[2], waiting, renewed[2]])[:600])

    def flags(unit: str) -> list[dict]:
        return [f for f in json.loads(project("loop", "check")[1] or "{}").get("findings", []) if f.get("unit") == unit and f["class"] in ("no_push", "silent_session", "never_started")]

    assert project("loop", "thread", "duet-review", "--state", "running", "--thread", "t-9")[0] == 0
    run.clock += 3600 * 3.5
    assert project("loop", "thread", "duet-review", "--state", "running")[0] == 0
    fresh = flags("duet-review")
    run.clock += 3600 * 2.5
    silent = flags("duet-review")
    run.step("review liveness: a review with a recent thread report is not flagged though it never pushes, and two silent hours later is flagged for report progress, never for a push",
             fresh == [] and [f["class"] for f in silent] == ["silent_session"] and "no report progress" in silent[0]["line"] and "push" not in silent[0]["line"].split("; fix:")[0],
             json.dumps([fresh, silent])[:500])

    completed = project("loop", "thread", "duet-review", "--state", "completed")
    closed = project("loop", "close", "duet-review", "--as", "verified", "--evidence", "-", stdin=b"one finding: parser.py:3 medium, unchecked input")
    run.step("review result: the finished review closes on its findings with no pull request, and the writer of the reviewed branch is still running",
             completed[0] == 0 and closed[0] == 0 and json_of(closed)["closed"] is True and "PRs:" not in card("duet-review")["body"] and card("writer")["status"] == "running",
             completed[2] + closed[2])

    packet = run.team / "packets" / "review-part.json"
    packet.parent.mkdir(exist_ok=True)
    packet.write_text(json.dumps(CHANGE))
    made = json_of(run.kit("handoff", "--project", PROJECT, "--part", "Export the catalog", "--title", "Export the catalog", "--packet", str(packet), "--outcome", "merged-pr", bot=CHIEF))
    add("from-part", "--part", str(int(made["id"])))
    coded = launch("from-part", "/faker-mode\n\nGOAL: export.\nCHANGES: repository: export\nNEEDS-MAC-TEST: no python\n")
    sent = json.loads(run.claude_log.read_text().splitlines()[-1])["argv"][1]
    run.step("card metadata: a coding brief with no OWNER DECISIONS line launches and carries the owner's decisions from its part's packet",
             coded[0] == 0 and f"OWNER DECISIONS: {CHANGE['decisions'][0]['id']}: {CHANGE['decisions'][0]['text']}" in sent, coded[2] or sent[:300])

    typed = "the owner wants CSV only, never XLSX"
    made = json_of(run.kit("handoff", "--project", PROJECT, "--part", "Import the catalog", "--title", "Import the catalog", "--decisions", typed, "--outcome", "merged-pr", bot=CHIEF))
    add("from-text", "--part", str(int(made["id"])))
    coded = launch("from-text", "/faker-mode\n\nGOAL: import.\nCHANGES: repository: import\nNEEDS-MAC-TEST: no python\n")
    sent = json.loads(run.claude_log.read_text().splitlines()[-1])["argv"][1]
    run.step("card metadata: decisions handed out as --decisions text, with no packet, also reach a coding brief that has no OWNER DECISIONS line",
             coded[0] == 0 and f"OWNER DECISIONS: {typed}" in sent, coded[2] or sent[:300])

    bare = launch("coding-unit", "/faker-mode\n\nGOAL: tidy.\nCHANGES: repository: tidy\nNEEDS-MAC-TEST: no python\n")
    sent = json.loads(run.claude_log.read_text().splitlines()[-1])["argv"][1]
    run.step("card metadata: a coding brief with no part and no OWNER DECISIONS line launches with no decisions line at all, and none is made up",
             bare[0] == 0 and "GOAL: tidy." in sent and not re.search(r"^OWNER DECISIONS:", sent, re.M), bare[2] or sent[:300])
