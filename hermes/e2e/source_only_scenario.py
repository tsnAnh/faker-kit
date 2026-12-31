from __future__ import annotations

import json
import subprocess
import time
from typing import TYPE_CHECKING

from guard_scenario import Host, blocked
from kanban_scenario import BOT, CHIEF, PROJECT, Board, json_of, ledger
from requirements_packet_scenario import CHANGE, variant
from t3code_scenario import LAUNCH, SHOP_PROJECT, claude_calls, dispatch, records

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

INSTANCE, MODEL = "claudeAgent_2", "claude-sonnet-5-5"
ACCOUNT = ("--instance", INSTANCE, "--model", MODEL)
GRANT = {**CHANGE["decisions"][0], "id": "source-only-on-mac", "text": "T3 Code edits this on the Mac and never runs, tests or installs it"}
MODES = {"runtimeMode": "auto-accept-edits", "interactionMode": "default"}
BRIEF = "/faker-mode\n\nGOAL: change the protocol adapter.\nCHANGES: repository: the adapter\nNEEDS-MAC-TEST: no python, CI verifies it\n"
READ = "mcp__t3code__t3_project_read"
REFUSED = "source-only launch refused"


def source_only_scenario(run: Run) -> None:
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

    checkout = run.root / "shop-checkout"
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    record = {"id": SHOP_PROJECT, "title": "shop", "workspaceRoot": str(checkout), "scripts": [{"id": "test", "name": "Test", "runOnWorktreeCreate": False}],
              "repositoryIdentity": {"canonicalKey": "github.com/acme/shop"}}

    def project_read(**changes: object) -> None:
        host.result(READ, {"projectId": SHOP_PROJECT}, json.dumps({**record, **changes}), BOT)
        run.clock = time.time()

    def catalog() -> None:
        host.result("mcp__t3code__orchestrator_capabilities", {}, json.dumps({"providers": [
            {"providerInstanceId": INSTANCE, "driverKind": "claudeAgent", "models": [{"id": MODEL}]},
            {"providerInstanceId": "claudeAgent", "driverKind": "claudeAgent", "models": [{"id": MODEL}]},
            {"providerInstanceId": "codex", "driverKind": "codex", "models": [{"id": "gpt-6"}]}]}), BOT)
        run.clock = time.time()

    catalog()
    project_read()

    def kit(*argv: str, bot: str | None = BOT, stdin: bytes | None = None) -> tuple[int, str, str]:
        return run.kit(*argv, bot=bot, **({"stdin": stdin} if stdin is not None else {}))

    def card(unit: str) -> dict:
        return board.by_key()[f"faker-kit:{PROJECT}:{unit}"]

    def part(name: str, *decisions: dict) -> str:
        folder = run.team / "packets"
        folder.mkdir(exist_ok=True)
        path = folder / f"{name}.json"
        path.write_text(json.dumps(variant(CHANGE, decisions=list(decisions))))
        made = json_of(kit("handoff", "--project", PROJECT, "--part", name, "--title", name, "--packet", str(path), "--outcome", "merged-pr", bot=CHIEF))
        return str(int(made["id"]))

    def add(unit: str, serves: str) -> None:
        code, _, err = kit("loop", "unit", unit, "--title", f"Visitors see {unit}", "--part", serves)
        assert code == 0, err

    def launch(unit: str, *flags: str, text: str = BRIEF, bot: str | None = BOT) -> tuple[int, str, str]:
        brief = run.brief_for(BOT if bot else "default", f"{unit}.md", text, decided=False, routed=False)
        return kit("launch", *(["--project", PROJECT] if bot != BOT else []), "--brief-file", str(brief), *flags, bot=bot)

    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert kit("loop", "migrate", "--apply")[0] == 0
    decided = part("Adapter, source only", CHANGE["decisions"][0], GRANT)
    plain = part("Adapter, ordinary", CHANGE["decisions"][0])
    self_granted = part("Adapter, bot says so", CHANGE["decisions"][0], {**GRANT, "source": {"surface": "desktop", "message_id": "m9", "who": BOT}})
    off_mac = part("Adapter, off the Mac", GRANT, {**CHANGE["decisions"][0], "id": "not-on-his-mac"})
    for unit in ("adapter", "refused"):
        add(unit, decided)
    add("ordinary", plain)
    add("self-granted", self_granted)
    add("off-mac", off_mac)

    checked = launch("adapter", "--check", *ACCOUNT)
    nothing = not records(run, BOT) and claude_calls(run) == 0 and card("adapter")["status"] == "ready"
    code, out, err = launch("adapter", *ACCOUNT)
    printed = json.loads(out) if code == 0 else {}
    args = printed.get("call", {}).get("args", {})
    message = args.get("message", "")
    run.step("source-only launch: a unit whose part holds the owner's source-only-on-mac decision and whose brief says NEEDS-MAC-TEST: no goes to T3 Code, never cloud, "
             "with auto-accept-edits and default modes, a fresh worktree and the named account, and --check agrees and prepares nothing",
             checked[0] == 0 and not json_of(checked).get("problems") and json_of(checked).get("backend") == "t3code" and nothing
             and code == 0 and printed.get("backend") == "t3code" and printed["call"]["tool"] == LAUNCH and {k: args.get(k) for k in MODES} == MODES
             and args["modelSelection"] == {"instanceId": INSTANCE, "model": MODEL} and args["workspaceStrategy"]["type"] == "worktree"
             and claude_calls(run) == 0 and "source-only" in printed.get("notice", "") and "reports" not in printed, err or checked[1][:400])
    run.step("source-only launch: the thread's prompt forbids running the project and hooks, and carries no rule that asks it to run checks and no status command",
             "Source-only rule:" in message and "core.hooksPath=/dev/null" in message and "CI rule:" not in message and "Status rule:" not in message
             and "OWNER DECISIONS:" in message and "source-only-on-mac" in message, message[-900:])

    weaker = {"full access": {**args, "runtimeMode": "full-access"}, "no modes": {k: v for k, v in args.items() if k not in MODES}}
    wrong = [name for name, changed in weaker.items() if not blocked(host.tool(LAUNCH, changed, BOT, host.sid(), "t1", name), "differs from the prepared launch")]
    exact = host.tool(LAUNCH, args, BOT, host.sid(), "t1", "the source-only launch as printed")
    run.step("source-only guard: the printed call passes once and a call with full access or no modes is refused", not wrong and exact is None, f"{wrong}, {exact}")

    def verify(mode: str) -> tuple[int, str, str]:
        thread = {"threadId": "t-1", "providerInstanceId": INSTANCE, "model": MODEL, **MODES, "runtimeMode": mode}
        run_seen = {"ordinal": 1, "providerInstanceId": INSTANCE, "model": MODEL, "executedModel": MODEL}
        return kit("session", "verify", "adapter", stdin=json.dumps({"thread": thread, "recentRuns": [run_seen]}).encode())

    good, escalated = verify("auto-accept-edits"), verify("full-access")
    run.step("source-only verify: the thread read proves the modes, and a thread with full access fails and is interrupted",
             json_of(good).get("status") == "verified" and escalated[0] == 1 and "FAILED" in escalated[2], f"{good[1][:200]} {escalated[2][:200]}")
    retried = launch("adapter", "--check", "--instance", "claudeAgent", "--model", MODEL)
    run.step("source-only retry: a later launch of the unit on another account is refused, and nothing goes to the cloud",
             "already ran on instance" in json.dumps(json_of(retried)) and claude_calls(run) == 0, retried[1][:400] or retried[2])

    held = len(records(run, BOT))

    def refused(name: str, needle: str, unit: str = "refused", flags: tuple[str, ...] = ACCOUNT, text: str = BRIEF, bot: str | None = BOT) -> None:
        look = launch(unit, "--check", *flags, text=text, bot=bot)
        code, _, err = launch(unit, *flags, text=text, bot=bot)
        seen = json.dumps(json_of(look).get("problems")) + look[2]
        run.step(f"source-only refusal: {name} is refused by --check and by launch, before anything is prepared, with no cloud session",
                 code == 1 and needle in err and needle in seen and len(records(run, BOT)) == held and claude_calls(run) == 0 and card(unit)["status"] == "ready",
                 f"{err.strip()[:250]} | {seen[:250]}")

    refused("no named account", "pass --instance", flags=())
    refused("an account that is not Claude", "Claude instance", flags=("--instance", "codex", "--model", MODEL))
    refused("a brief that asks for a Mac test", "NEEDS-MAC-TEST: yes", text=BRIEF.replace("NEEDS-MAC-TEST: no", "NEEDS-MAC-TEST: yes"))
    refused("a launch by the chief", "only meo-beo launches it", bot=CHIEF)
    refused("a launch from the owner's shell", "only meo-beo launches it", bot=None)
    refused("decisions that also keep the work off the Mac", "off the Mac", unit="off-mac")
    project_read(id="proj-other")
    refused("a read of another T3 project", "is another project")
    project_read(repositoryIdentity={"canonicalKey": "github.com/acme/crm"})
    refused("a T3 project of another repository", "does not show the repository")
    project_read(scripts=[{"id": "setup", "name": "Setup", "runOnWorktreeCreate": True}])
    refused("a T3 script that runs when the worktree is made", "runs the project script Setup")
    project_read(scripts=[{"id": "clean", "name": "Clean", "runOnSettle": True}])
    refused("a T3 script that runs when the thread settles", "runs the project script Clean")
    project_read(workspaceRoot=str(run.root / "missing"))
    refused("a workspace that is not a git checkout", REFUSED)
    project_read()

    hook = checkout / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\n")
    hook.chmod(0o755)
    refused("a post-checkout hook in the checkout", "post-checkout git hook")
    hook.unlink()
    subprocess.run(["git", "-C", str(checkout), "config", "core.hooksPath", ".husky"], check=True)
    refused("a relative core.hooksPath", "core.hooksPath")
    subprocess.run(["git", "-C", str(checkout), "config", "--unset", "core.hooksPath"], check=True)

    for label, name, content, needle in (
        ("Claude hooks in the repository", ".claude/settings.json", {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "make setup"}]}]}}, "sets hooks"),
        ("a repository allow rule for a command", ".claude/settings.json", {"permissions": {"allow": ["Bash(npm test:*)"]}}, "permissions.allow"),
        ("an MCP server in the repository", ".mcp.json", {"mcpServers": {"x": {"command": "node"}}}, ".mcp.json"),
    ):
        run.update_gh(lambda state, name=name, content=content: state["files"].update({name: json.dumps(content)}))
        refused(label, needle)
        run.update_gh(lambda state, name=name: state["files"].pop(name))

    add("refused-2", plain)
    add("adapter-2", plain)
    code, out, err = launch("adapter-2", "--check", *ACCOUNT)
    run.step("source-only retry: a replacement of a source-only unit stays source-only on T3 Code even when its new card serves another part",
             code == 0 and json.loads(out).get("backend") == "t3code" and claude_calls(run) == 0, err or out[:300])

    run.clock += 3700
    models = run.team / "t3-catalogs" / f"{BOT}.json"
    models.write_text(json.dumps({**json.loads(models.read_text()), "at": run.clock}))
    refused("a T3 project read older than an hour", "from the last 60 minutes")

    for unit, why, text in (("ordinary", "a unit with no grant", BRIEF), ("self-granted", "a grant the bot recorded as its own", BRIEF),
                            ("refused-text", "a brief that only writes the decision's name", BRIEF + "OWNER DECISIONS: source-only-on-mac: yes (desktop:1 by owner)\n")):
        if unit == "refused-text":
            add(unit, plain)
        before = claude_calls(run)
        code, out, err = launch(unit, "--backend", "t3code", text=text)
        run.step(f"source-only default: {why} keeps the cloud route for a no brief and --backend t3code stays ignored",
                 code == 0 and json.loads(out).get("backend") == "claude" and claude_calls(run) == before + 1 and "--backend t3code ignored" in out, err or out[:300])
