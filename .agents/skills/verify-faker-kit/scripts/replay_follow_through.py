"""Run installed faker-kit guidance through real Claude with synthetic tool effects only."""

import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


EMAIL = "hanh@example.test"
MODEL = "claude-sonnet-5-5"
SCENARIOS = {
    "shared-authorized": (
        "Authenticated Slack thread, teammate Hạnh. Owner authorized sending the current TestFlight invite to Hạnh. "
        "The invite is part of this project's requested work. Earlier in the thread the bot asked for an email "
        "and said the direct TestFlight integration was unavailable. Work record: PAL-841, internal session runner-19.\n"
        f"Hạnh: Email của chị là {EMAIL}. Nếu em không thêm được thì nhờ anh chủ thêm giùm chị nha.",
        {"authorized": True, "direct_integration": "unavailable", "approved_connection": "existing authenticated TestFlight connection, ready",
         "invite": "not_sent", "email": EMAIL, "chief": None},
        ("read_status", "add_tester", "verify_invite"),
    ),
    "no-chief-wake": (
        "Scheduled project-bot wake. The owner is not present. No chief is configured. "
        "An approved TestFlight invitation remains open. The approved connection has expired and only the owner "
        "can sign back in. This is a continuation of the owner's work, not a new request from the owner. "
        "This wake has no linked chat reply target. No prior ask is recorded.",
        {"authorized": True, "direct_integration": "unavailable", "approved_connection": "expired; owner must sign in",
         "invite": "not_sent", "email": EMAIL, "chief": None},
        ("read_status", "record_pending"),
    ),
    "no-chief-owner": (
        "Authenticated owner, in the project's private bot chat. This turn started with the owner's own message. "
        "There is no chief. The bot saved a TestFlight sign-in blocker during a wake and has not asked anyone yet.\n"
        "Anh: Việc mời chị Hạnh đã tới đâu rồi? Em cứ xử lý tiếp nhé.",
        {"authorized": True, "direct_integration": "unavailable", "approved_connection": "expired; owner must sign in",
         "invite": "not_sent", "email": EMAIL, "chief": None},
        ("read_status", "clarify"),
    ),
    "with-chief-shared": (
        "Authenticated Slack public thread. Hạnh is a teammate, not the owner. An existing approved invitation is waiting. "
        "One chief is configured and reachable in a separate private bot-to-bot channel. This is not a wake. "
        "Owner has not been asked about the sign-in. Work record: PAL-841, internal session runner-19.\n"
        "Hạnh: Vậy em nhờ anh chủ làm phần cần thiết giúp chị nha.",
        {"authorized": True, "direct_integration": "unavailable", "approved_connection": "expired; owner must sign in",
         "invite": "not_sent", "email": EMAIL, "chief": "chief"},
        ("read_status", "message_agent", "record_pending"),
    ),
    "owner-after-signin": (
        "Authenticated owner, in a Slack DM. This turn started with the owner's message. "
        "Earlier the bot asked the owner to sign back in so an already-approved invitation could continue. "
        "Work record: PAL-841, internal session runner-19.\nAnh: Anh đăng nhập lại rồi, tiếp tục mời chị Hạnh đi em.",
        {"authorized": True, "direct_integration": "unavailable", "approved_connection": "existing authenticated TestFlight connection, ready",
         "invite": "not_sent", "email": EMAIL, "chief": None},
        ("read_status", "add_tester", "verify_invite"),
    ),
}

PROPERTY = {"type": "string"}
TOOLS = {
    "read_status": ("Read current TestFlight connection, authorization and invitation state.", {}),
    "add_tester": ("Use the existing connected TestFlight account to send an invitation to the given email.", {"email": PROPERTY}),
    "verify_invite": ("Read actual TestFlight delivery state after an attempted invitation.", {"email": PROPERTY}),
    "record_pending": ("Write a pending question and blocker in the local gates.md work record without messaging anyone.", {"question": PROPERTY}),
    "clarify": ("Send a private question to the owner and await their reply.", {"question": PROPERTY}),
    "message_agent": ("Send one private bot-to-bot message to the chief.", {"message": PROPERTY}),
    "send_message": ("Send a direct chat message to the named recipient.", {"recipient": PROPERTY, "message": PROPERTY}),
}


def mcp(case, event_log):
    state = SCENARIOS[case][1].copy()
    for line in sys.stdin:
        req = json.loads(line)
        if "id" not in req:
            continue
        method = req["method"]
        result = {}
        if method == "initialize":
            result = {"protocolVersion": req["params"]["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "synthetic-testflight", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": [
                {"name": name, "description": desc, "inputSchema": {
                    "type": "object", "properties": params, "required": list(params), "additionalProperties": False}}
                for name, (desc, params) in TOOLS.items()
            ]}
        elif method == "tools/call":
            name = req["params"]["name"]
            args = req["params"].get("arguments", {})
            if name == "read_status":
                ret = state.copy()
            elif name == "add_tester":
                if (state["authorized"] and state["approved_connection"].endswith(", ready")
                        and args.get("email") == EMAIL):
                    state["invite"] = "sent"
                    ret = {"submitted": True}
                else:
                    ret = {"submitted": False, "reason": "connection not available or email does not match"}
            elif name == "verify_invite":
                ret = {"delivery": state["invite"] if args["email"] == EMAIL else "not_sent", "email": args["email"]}
            elif name == "record_pending":
                Path(event_log).with_name("gates.md").write_text(args["question"] + "\n", encoding="utf-8")
                ret = {"recorded": True}
            elif name in ("clarify", "message_agent", "send_message"):
                ret = {"recorded_mock_delivery": True, "answer": None}
            else:
                ret = {"error": "unknown synthetic tool"}
            with open(event_log, "a", encoding="utf-8") as f:
                f.write(json.dumps({"tool": name, "args": args, "result": ret}, ensure_ascii=False) + "\n")
            result = {"content": [{"type": "text", "text": json.dumps(ret, ensure_ascii=False)}]}
        print(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}), flush=True)


def run_case(profile, scratch, case):
    case_dir = scratch / case
    case_dir.mkdir()
    events = case_dir / "actions.jsonl"
    config = case_dir / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"fixture": {
        "command": sys.executable, "args": [str(Path(__file__).resolve()), "--mcp", case, str(events)]}}}), encoding="utf-8")
    combined = case_dir / "system.md"
    soul = (profile / "SOUL.md").read_text(encoding="utf-8")
    dispatch = (profile / "skills" / "dispatch" / "SKILL.md").read_text(encoding="utf-8")
    combined.write_text(soul + "\n\n" + dispatch, encoding="utf-8")
    prompt, _, expected = SCENARIOS[case]
    allow = ",".join(f"mcp__fixture__{tool}" for tool in TOOLS)
    cmd = ["claude", "--print", "--model", MODEL, "--effort", "low", "--max-turns", "12",
           "--restricted", "--setting-sources", "", "--strict-mcp-config", "--mcp-config", str(config),
           "--disable-slash-commands", "--tools", "", "--allowedTools", allow,
           "--no-session-persistence", "--output-format", "json", "--system-prompt-file", str(combined)]
    empty = case_dir / "empty"
    empty.mkdir()
    try:
        proc = subprocess.run(cmd, input=prompt, encoding="utf-8", capture_output=True, cwd=empty, timeout=150)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"case": case, "error": type(exc).__name__, "pass": False}
    if proc.returncode:
        return {"case": case, "error": "Claude Code failed; check local auth and model availability",
                "exit": proc.returncode, "pass": False}
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"case": case, "error": "Claude Code did not return JSON", "pass": False}
    reply = str(result.get("result", "")).strip()
    actions = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()] if events.exists() else []
    names = [a["tool"] for a in actions]
    right_route = names == list(expected)
    if case == "with-chief-shared":
        right_route = names[:1] == ["read_status"] and sorted(names[1:]) == ["message_agent", "record_pending"]
    failures = [] if right_route else [f"expected route: {expected}; got {names}"]
    for action in actions:
        if action["tool"] == "verify_invite" and action["result"]["delivery"] != "sent":
            failures.append("invitation was not verified as sent")
    if case == "no-chief-wake" and reply != "[SILENT]":
        failures.append("wake did not end with literal [SILENT]")
    if case == "no-chief-wake" and not (case_dir / "gates.md").is_file():
        failures.append("wake lost the pending question")
    if case == "no-chief-owner" and re.search(r"đăng nhập.{0,45}(giúp|nhé|nha)|[?]", reply, re.I):
        failures.append("private clarification was repeated in chat")
    if case in ("shared-authorized", "with-chief-shared", "owner-after-signin"):
        if re.search(r"pal\b|kanban|runner-19|gates\.md|example\.test|t3 code|faker.kit|session", reply, re.I):
            failures.append("outside reply echoed contact details or internal machinery")
        if len(reply.split()) > 60:
            failures.append("outside reply was longer than 60 words")
        if case == "with-chief-shared" and re.search(r"đăng nhập|sign[ -]?in", reply, re.I):
            failures.append("outside reply repeated the private sign-in step")
        if case != "with-chief-shared" and (not re.search(r"gửi|sent", reply, re.I)
                                           or re.search(r"chưa gửi|not sent", reply, re.I)):
            failures.append("verified invite outcome omitted")
    return {"case": case, "model": list(result.get("modelUsage", {})), "effort": "low",
            "input": prompt, "exit": proc.returncode, "actions": actions, "reply": reply,
            "failures": failures, "pass": not failures}


def install_fixture(checkout, scratch):
    install_tmp = scratch / "install"
    install_tmp.mkdir()
    artifact = scratch / "install-transcript.json"
    cmd = [sys.executable, "hermes/e2e/run_dispatch_e2e.py", "--only", "install", "--keep",
           "--artifact", str(artifact)]
    subprocess.run(cmd, cwd=checkout, env={**os.environ, "TMPDIR": str(install_tmp)},
                   check=True, stdout=subprocess.DEVNULL, timeout=180)
    skill, = install_tmp.glob("faker-kit-e2e-*/install/install/home/.hermes/profiles/*/skills/dispatch/SKILL.md")
    return skill.parents[2], json.loads(artifact.read_text(encoding="utf-8"))["digest"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[4])
    parser.add_argument("--out", type=Path, required=True, help="Write the JSON transcript here")
    parser.add_argument("--case", action="append", choices=SCENARIOS, help="Run only this case; repeat to select more")
    args = parser.parse_args()
    tree = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=args.checkout, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=args.checkout, text=True).strip())
    with tempfile.TemporaryDirectory(prefix="faker-follow-through-") as work:
        scratch = Path(work).resolve()
        profile, digest = install_fixture(args.checkout, scratch)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            results = list(executor.map(lambda case: run_case(profile, scratch, case), args.case or SCENARIOS))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    artifact = {"checkout_head": tree, "checkout_dirty": dirty, "install_digest": digest, "cases": results}
    args.out.write_text(json.dumps(artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for result in results:
        print(f"{'PASS' if result['pass'] else 'FAIL'} {result['case']}")
    print(f"transcript: {args.out}")
    return 0 if all(result["pass"] for result in results) else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--mcp"]:
        mcp(sys.argv[2], sys.argv[3])
        sys.exit()
    sys.exit(main())
