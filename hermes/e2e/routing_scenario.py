from __future__ import annotations

import json
import time
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import dispatch_skill
from t3code_scenario import DEFAULT_SELECTION, GOOD, LAUNCH, MAPPED_PROJECT, NO_PROJECT, SHOP_PROJECT, claude_calls, dispatch, records, remove_dispatch, seed_catalog

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HERMES = Path(__file__).resolve().parent.parent
BASE = "/faker-mode\n\nGOAL: unit routing.\nOWNER DECISIONS: none: e2e fixture\nCHANGES: repository: e2e fixture\n"
STALE_FILE = {"backend": "t3code", "max_in_flight": 5, "t3code": GOOD["t3code"]}
CLAUDE_FILE = {"backend": "claude", "max_in_flight": 1, "forbidden_paths": ["infra/"]}


def brief(run: Run, name: str, *lines: str) -> Path:
    return run.brief(name, BASE + "".join(f"{line}\n" for line in lines), changes=False, routed=False)


def launch(run: Run, name: str, *lines: str, flags: tuple[str, ...] = ()) -> tuple[int, dict, str]:
    code, out, err = run.kit("launch", "--brief-file", str(brief(run, name, *lines)), *flags)
    return code, json.loads(out) if out.strip() else {}, err.strip()


def kit_held(run: Run) -> None:
    guard_file = run.team / "guard.yaml"
    guard_file.write_text(guard_file.read_text().replace("trusted_authors:", f't3code_projects:\n  Acme/Shop: "{MAPPED_PROJECT}"\ntrusted_authors:', 1))


def cloud(printed: dict) -> bool:
    return printed.get("backend") == "claude" and str(printed.get("session", "")).startswith("https://claude.ai/code/") and "call" not in printed


def mac(printed: dict, project: str) -> bool:
    args = printed.get("call", {}).get("args", {})
    return (printed.get("backend") == "t3code" and printed["call"]["tool"] == LAUNCH and "session" not in printed and args.get("projectId") == project
            and args.get("modelSelection") == DEFAULT_SELECTION and printed.get("model_defaulted") == "claudeAgent/claude-sonnet-5-5" and "max_in_flight" not in printed)


def routing_scenario(run: Run, routing: ModuleType) -> None:
    forms = ("`NEEDS-MAC-TEST: yes <reason>`", "`NEEDS-MAC-TEST: no <reason>`", '"NEEDS-MAC-TEST: no docs only"', '"NEEDS-MAC-TEST: yes SwiftUI settings screen"', routing.MAC_TEST_RULE)
    run.clock = time.time()
    seed_catalog(run, "meo-beo")
    kit_held(run)
    start, kept = claude_calls(run), len(records(run, "meo-beo"))

    dispatch(run, STALE_FILE)
    code, printed, err = launch(run, "t3-file-no.md", "NEEDS-MAC-TEST: no docs only")
    run.step("needs-mac-test routing: a repository whose dispatch.json says t3code, with a brief that says no, launches on Claude Code cloud and prints the choice and the reason",
             code == 0 and cloud(printed) and printed.get("routing") == "backend: claude (NEEDS-MAC-TEST: no, docs only)" and claude_calls(run) == start + 1
             and len(records(run, "meo-beo")) == kept, err or json.dumps(printed)[:300])
    notice = str(printed.get("notice", ""))
    run.step("needs-mac-test routing: a dispatch.json that still has backend and max_in_flight draws one notice saying they are ignored, and is never edited",
             "backend and max_in_flight" in notice and "ignored" in notice and notice.count("\n") == 0 and run.gh_now()["files"][".agents/dispatch.json"] == json.dumps(STALE_FILE), notice)

    dispatch(run, CLAUDE_FILE)
    code, printed, err = launch(run, "claude-file-yes.md", "NEEDS-MAC-TEST: yes SwiftUI settings screen")
    run.step("needs-mac-test routing: a repository whose dispatch.json says claude, with a brief that says yes, prints the T3 call with the kit-held project and the default model, no session",
             code == 0 and mac(printed, MAPPED_PROJECT) and printed.get("routing") == "backend: t3code (NEEDS-MAC-TEST: yes, SwiftUI settings screen)"
             and claude_calls(run) == start + 1 and "max_in_flight" in str(printed.get("notice", "")), err or json.dumps(printed)[:300])

    shipped = (HERMES.parent / ".agents" / "dispatch.json").read_text()
    dispatch(run, shipped)
    code, printed, err = launch(run, "shipped-no.md", "NEEDS-MAC-TEST: no docs only")
    code2, printed2, err2 = launch(run, "shipped-yes.md", "NEEDS-MAC-TEST: yes SwiftUI settings screen")
    run.step("shipped dispatch.json: with this repository's own file, no routes to Claude Code cloud and yes prints the T3 call, both with no ignored-setting notice, and the file is never edited",
             code == 0 and cloud(printed) and "notice" not in printed and code2 == 0 and mac(printed2, MAPPED_PROJECT) and "notice" not in printed2
             and run.gh_now()["files"][".agents/dispatch.json"] == shipped, err or err2 or json.dumps([printed, printed2])[:300])

    remove_dispatch(run)
    code, printed, err = launch(run, "no-file-no.md", "NEEDS-MAC-TEST: no scripts only")
    code2, printed2, err2 = launch(run, "no-file-yes.md", "NEEDS-MAC-TEST: YES iOS simulator run")
    run.step("needs-mac-test routing: a repository with no dispatch.json routes the same, with no notice, and yes and no are read in any case",
             code == 0 and cloud(printed) and printed.get("routing") == "backend: claude (NEEDS-MAC-TEST: no, scripts only)" and "notice" not in printed
             and code2 == 0 and mac(printed2, MAPPED_PROJECT) and printed2.get("routing") == "backend: t3code (NEEDS-MAC-TEST: yes, iOS simulator run)" and "notice" not in printed2,
             err or err2 or json.dumps([printed, printed2])[:300])

    held = run.team / "guard.yaml"
    kept_guard = held.read_text()
    held.write_text(kept_guard.replace(f'  Acme/Shop: "{MAPPED_PROJECT}"\n', ""))
    before = claude_calls(run)
    code, _, err = launch(run, "unheld-none.md", "NEEDS-MAC-TEST: yes device run")
    dispatch(run, {"t3code": GOOD["t3code"]})
    code2, filed, err2 = launch(run, "unheld-file.md", "NEEDS-MAC-TEST: yes device run")
    run.step("needs-mac-test routing: the T3 project is the kit-held one; only when the kit holds none is the file's t3code object read, with a notice, and with neither launch refuses",
             code == 1 and NO_PROJECT in err and code2 == 0 and filed.get("call", {}).get("args", {}).get("projectId") == SHOP_PROJECT
             and "no kit-held T3 project for acme/shop" in str(filed.get("notice", "")) and claude_calls(run) == before, err or err2 or json.dumps(filed)[:300])
    held.write_text(kept_guard)
    remove_dispatch(run)

    before = claude_calls(run)
    wrong = []
    cases = {
        "a missing line": ((), "claude", "NEEDS-MAC-TEST line missing or not yes or no, assumed no", "found: no NEEDS-MAC-TEST: line"),
        "an empty line": (("NEEDS-MAC-TEST:",), "claude", "assumed no", "found: NEEDS-MAC-TEST: ;"),
        "an answer that is not yes or no": (("NEEDS-MAC-TEST: maybe docs only",), "claude", "assumed no", "found: NEEDS-MAC-TEST: maybe docs only"),
        "a no with no reason": (("NEEDS-MAC-TEST: no",), "claude", "NEEDS-MAC-TEST: no, no reason given", None),
        "a yes with no reason": (("NEEDS-MAC-TEST: yes   ",), "t3code", "NEEDS-MAC-TEST: yes, no reason given", None),
        "two lines": (("NEEDS-MAC-TEST: no docs", "NEEDS-MAC-TEST: yes screen"), "claude", "NEEDS-MAC-TEST: no, docs", "2 NEEDS-MAC-TEST: lines; the first decides"),
    }
    for name, (lines, backend, reason, found) in cases.items():
        code, printed, err = launch(run, "decided-line.md", *lines)
        notice = str(printed.get("notice", ""))
        assumed = "assumed no" in reason
        if (code != 0 or printed.get("backend") != backend or reason not in str(printed.get("routing"))
                or (found is not None and found not in notice) or (assumed and not all(form in notice for form in forms[:2] + forms[2:4]))
                or (not assumed and found is None and notice)):
            wrong.append(f"{name}: {err[:160] or json.dumps(printed)[:200]}")
    run.step("needs-mac-test routing: a missing, empty, malformed or doubled line goes on as no (or the first line) with the choice in routing and a notice with the form",
             not wrong and claude_calls(run) == before + sum(1 for _, backend, _, _ in cases.values() if backend == "claude"), wrong[0] if wrong else f"{len(cases)} launches")

    kit_held(run)
    before = claude_calls(run)
    code, mismatched, err = launch(run, "mismatch-no.md", "NEEDS-MAC-TEST: no docs only", flags=("--backend", "t3code"))
    code2, forced, err2 = launch(run, "mismatch-yes.md", "NEEDS-MAC-TEST: yes SwiftUI settings screen", flags=("--backend", "t3code"))
    run.clock += 3601
    seed_catalog(run, "meo-beo")
    code3, plain, err3 = launch(run, "mismatch-yes.md", "NEEDS-MAC-TEST: yes SwiftUI settings screen")
    code4, other, err4 = launch(run, "mismatch-value.md", "NEEDS-MAC-TEST: no docs only", flags=("--backend", "codex"))
    run.step("needs-mac-test routing: --backend t3code on a no brief or another --backend value is ignored with a notice and the unit launches on cloud; on a yes brief it changes nothing",
             code == 0 and cloud(mismatched) and "--backend t3code ignored" in str(mismatched.get("notice")) and "NEEDS-MAC-TEST: no, docs only" in str(mismatched.get("notice"))
             and "Claude Code cloud" in str(mismatched.get("notice")) and code4 == 0 and cloud(other) and "--backend codex ignored" in str(other.get("notice"))
             and claude_calls(run) == before + 2
             and code2 == 0 and code3 == 0 and mac(forced, MAPPED_PROJECT) and forced.get("call") == plain.get("call") and forced.get("routing") == plain.get("routing"),
             err or err2 or err3 or err4 or json.dumps(forced)[:200])
    code, out, err = run.kit("launch", "--check", "--backend", "t3code", "--brief-file", str(brief(run, "mismatch-check.md", "NEEDS-MAC-TEST: no docs only")))
    report = json.loads(out) if out.strip() else {}
    run.step("needs-mac-test routing: --check lists the ignored --backend as a notice, stays ok and starts nothing", code == 0 and report.get("ok") is True and report.get("started") is False
             and "--backend t3code ignored" in str(report.get("notice")), out[:300] or err)

    dispatch(run, STALE_FILE)
    code, printed, err = launch(run, "incident-main-red.md", "NEEDS-MAC-TEST: yes test the repository fix")
    run.step("needs-mac-test routing: a repository fix for an incident follows the normal backend choice, regardless of the filename",
             code == 0 and mac(printed, MAPPED_PROJECT)
             and printed.get("routing") == "backend: t3code (NEEDS-MAC-TEST: yes, test the repository fix)", err or json.dumps(printed)[:300])

    checks = {}
    for name, line, expected in (("cloud", "NEEDS-MAC-TEST: no docs only", "claude"), ("mac", "NEEDS-MAC-TEST: yes preview in the iOS simulator", "t3code")):
        before = claude_calls(run), len(records(run, "meo-beo"))
        code, out, err = run.kit("launch", "--check", "--brief-file", str(brief(run, f"check-{name}.md", line)))
        shown = json.loads(out) if out.strip() else {}
        code2, real, err2 = launch(run, f"check-{name}.md", line)
        checks[name] = (code == 0 and shown.get("ok") is True and shown.get("started") is False and shown.get("backend") == expected == real.get("backend")
                        and shown.get("routing") == real.get("routing") and code2 == 0 and (claude_calls(run), len(records(run, "meo-beo"))) != before)
    run.step("needs-mac-test routing: launch --check shows the same backend and reason as the real launch and starts and writes nothing", all(checks.values()), json.dumps(checks))

    texts = {path: path.read_text() for path in (dispatch_skill.REFERENCES / "launch-a-unit.md", HERMES.parent / "docs" / "how-to" / "dispatch-with-hermes.md")}
    sources = sorted(str(path.relative_to(HERMES)) for path in HERMES.rglob("*.py") if "e2e" not in path.parts and "vendor" not in path.parts and routing.MAC_TEST_YES in path.read_text())
    run.step("needs-mac-test routing: the two lists of what needs a Mac test live in one constant that the refusal text, the dispatch skill and the dispatch page all print",
             sources == ["lib/faker_kit_routing.py"] and all(routing.MAC_TEST_RULE in text for text in texts.values()), ", ".join(sources))
