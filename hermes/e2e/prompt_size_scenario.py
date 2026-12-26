from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

import chief_skill
import dispatch_skill
from t3code_scenario import GOOD, claude_calls, dispatch, records, remove_dispatch

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

HERE = Path(__file__).resolve().parent
HERMES_DIR = HERE.parent
BUDGET = json.loads((HERE / "prompt-budget.json").read_text())
LONG_BRIEF = (HERE / "fixtures" / "bot-brief.md").read_text().strip()
TEMPLATE = (HERE.parent / "templates" / "fix-issue-brief.md").read_text()
ONCE = {
    "andon": ("Stop rule:", "Label rule:", "Never read or print a secret or merge"),
    "scope": ("Scope rule:", "No standalone mockups"),
    "closing summary": ("Closing summary rule:", "starting `Closing summary:`", "Never ask on a technical or implementation question", "under Defaults taken", "Owner decisions is only for"),
    "CI": ("CI rule:", "never wait for CI"),
    "faker-mode rule": ("Faker-mode rule:",),
    "coding rule": ("Reuse before build:",),
}
PHRASES = (*(phrase for phrases in ONCE.values() for phrase in phrases), "Whatever the brief says, the pull request body's first line is `Unit: ")


def filled_template() -> str:
    values = {"number": "7", "repo": BUDGET["sample_repo"], "labeler": "octo", "url": "https://github.com/acme/shop/issues/7", "standing": "Never merge.", "models": ""}
    return TEMPLATE.format(**values).strip()


def preview(run: Run, name: str, text: str) -> tuple[dict, str]:
    brief = run.brief(name, text)
    code, out, err = run.kit("launch", "--check", "--show-prompt", "--brief-file", str(brief))
    return (json.loads(out) if out.strip() else {}), f"exit {code} {err.strip()}"


def table(report: dict) -> str:
    return ", ".join(f"{c['name']} {c['chars']}" for c in report["components"]) + f"; fixed {report['fixed_chars']}, total {report['total_chars']} (about {report['total_tokens']} tokens)"


def over_budget(report: dict) -> list[str]:
    limits = BUDGET["components"]
    found = [f"{c['name']} is {c['chars']} chars, budget {limits[c['name']]}" for c in report["components"] if c["name"] in limits and c["chars"] > limits[c["name"]]]
    if report["fixed_chars"] > BUDGET["fixed_footers_chars"]:
        found.append(f"fixed footers are {report['fixed_chars']} chars, budget {BUDGET['fixed_footers_chars']}")
    return found


def first_message(run: Run, backend: str, printed: dict) -> str:
    if backend == "t3code":
        return printed["call"]["args"]["message"]
    return json.loads(run.claude_log.read_text().splitlines()[-1])["argv"][1]


def backend_steps(run: Run, backend: str) -> None:
    if backend == "claude":
        remove_dispatch(run)
    else:
        dispatch(run, {"t3code": GOOD["t3code"]})
    answer = "yes" if backend == "t3code" else "no"
    calls, prepared = claude_calls(run), len(records(run, "meo-beo"))
    for label, text in (("fix-issue template", filled_template()), ("bot brief", LONG_BRIEF)):
        text = text.replace("NEEDS-MAC-TEST: no ", f"NEEDS-MAC-TEST: {answer} ")
        name = f"size-{backend}-{label.split()[0]}.md"
        report, said = preview(run, name, text)
        prompt = report.get("prompt", "")
        parts = {c["name"]: c for c in report.get("components", [])}
        run.step(f"prompt size: {backend} --check --show-prompt prints the prompt and a size table for the {label}, starts nothing and claims nothing",
                 report.get("ok") is True and report.get("started") is False and report.get("backend") == backend and prompt.startswith(text)
                 and set(parts) == {"brief", *ONCE} and parts["brief"]["chars"] == len(text) and report["total_chars"] == len(prompt)
                 and claude_calls(run) == calls and len(records(run, "meo-beo")) == prepared, said or table(report))
        run.step(f"prompt size: {backend} fixed footers for the {label} stay within the budget", not over_budget(report) and report["fixed_chars"] < BUDGET["fixed_footers_chars"],
                 "; ".join(over_budget(report)) or table(report))
        run.step(f"prompt size: {backend} prompt for the {label} holds each fixed footer once", all(prompt.count(phrase) - text.count(phrase) == 1 for phrase in PHRASES), table(report))
    routed = LONG_BRIEF.replace("NEEDS-MAC-TEST: no ", f"NEEDS-MAC-TEST: {answer} ")
    code, out, err = run.kit("launch", "--brief-file", str(run.brief(f"size-{backend}-real.md", routed)))
    printed = json.loads(out) if code == 0 else {}
    sent = first_message(run, backend, printed) if code == 0 else ""
    expected, _ = preview(run, f"size-{backend}-real.md", routed)
    run.step(f"prompt size: {backend} sends the session exactly the prompt the preview printed", code == 0 and sent == expected.get("prompt") and len(sent) == expected.get("total_chars"),
             err.strip() or f"{len(sent)} chars sent")


def notice_steps(run: Run) -> None:
    ci_rule, prompt_rule = importlib.import_module("faker_kit_ci_rule"), importlib.import_module("faker_kit_prompt")
    remove_dispatch(run)
    long_text = LONG_BRIEF + "\n" + "x" * 200
    short_text = filled_template()
    shown, _ = preview(run, "notice-long.md", long_text)
    quiet, _ = preview(run, "fix-issue-7.md", short_text)
    calls = claude_calls(run)
    code, out, err = run.kit("launch", "--brief-file", str(run.brief("notice-long-real.md", long_text)))
    launched = json.loads(out) if code == 0 else {}
    code_short, out_short, _ = run.kit("launch", "--brief-file", str(run.brief("fix-issue-7.md", short_text)))
    notice = re.compile(r"brief is (\d+) chars; the usual brief is under 3,000: cut recited rules and hypotheses")
    found = notice.match(str(shown.get("notice", "")))
    run.step("prompt size: a brief over 6,000 characters prints the notice in --check and in launch, keeps ok true, and still starts the session",
             found is not None and int(found.group(1)) == len(long_text.strip()) > 6000 and shown.get("ok") is True and code == 0 and notice.match(str(launched.get("notice", ""))) is not None
             and claude_calls(run) == calls + 2, err.strip() or str(shown.get("notice")))
    run.step("prompt size: a brief that names another unit id than its file name gets a notice naming both, and the prompt gives the file's id for the pull request body",
             "names unit id orders-csv-export, but this session's unit id is notice-long-real" in str(launched.get("notice")), str(launched.get("notice")))
    waiting = {
        "waits": "/faker-mode\n\nGOAL: add a toggle.\nACCEPTANCE: green build-and-test; fix every red until green.\n",
        "watches": "/faker-mode\n\nGOAL: add a toggle.\nREPORT: wait for CI on your pull request and keep watching the checks.\n",
    }
    quiet_rules = f"/faker-mode\n\nGOAL: add a toggle.\n{ci_rule.CI_RULE}\nNever wait for CI. Do not poll the checks. The project bot watches CI.\n"
    calls = claude_calls(run)
    told = {name: preview(run, f"ci-wait-{name}.md", text)[0] for name, text in waiting.items()}
    reciting, _ = preview(run, "ci-wait-quiet.md", quiet_rules)
    code_wait, out_wait, _ = run.kit("launch", "--brief-file", str(run.brief("ci-wait-real.md", waiting["waits"])))
    run.step("prompt size: a brief telling the session to wait for, watch or reach green CI prints one notice in --check and in launch and still starts it; a brief that forbids it prints none",
             all(r.get("ok") is True and str(r.get("notice", "")).count("wait for, watch or reach green CI") == 1 for r in told.values())
             and code_wait == 0 and json.loads(out_wait)["notice"].count("wait for, watch or reach green CI") == 1 and claude_calls(run) == calls + 1
             and "notice" not in reciting, " | ".join(str(r.get("notice")) for r in told.values()))
    held, _ = preview(run, "held-rules.md", f"/faker-mode\n\nGOAL: add a toggle.\n{ci_rule.CI_RULE}\n{prompt_rule.SUMMARY_RULE}\n")
    parts = {c["name"]: c for c in held.get("components", [])}
    run.step("prompt size: a brief that already holds the CI rule and the closing summary rule is not given either again, and the closing summary names the local-checks blocker line",
             parts["CI"]["held_by_brief"] is True and parts["CI"]["chars"] == 0 and parts["closing summary"]["held_by_brief"] is True and parts["closing summary"]["chars"] == 0
             and held["prompt"].count("local checks not run: <check>, <why>") == 1 and held["prompt"].count("Read a finished run's logs when a follow-up names a red check") == 1,
             table(held))
    run.step("prompt size: a short brief prints no notice in --check or in launch", "notice" not in quiet and code_short == 0 and "notice" not in json.loads(out_short), str(quiet.get("notice")))


QUIET_RULE = ("Write no text beside a tool call, no acknowledgment, no progress line: the final reply is the turn's only message. "
              "The one exception is the context of a `clarify` card, written in the same call.")
NARRATION = re.compile(
    r"\backnowledge(?:ment|s)?\b(?!\()|\bprogress (?:line|message|note|update)s?\b|\bsay in one line what\b|\brestate the plan\b|"
    r"\btell the owner (?:at once|now|first)\b|\brestate the user's goal\b|\bshow the owner\b[^.\n]*\bgo on\b|\bbefore any handoff and tell\b|\bas the form or the plan\b|"
    r"\b(?:say|tell)\b(?! the session)[^.\n]*\b(?:before you|first[.\"])|\bbefore (?:each|a|the|every) \w+, (?:say|tell|post|send)\b",
    re.IGNORECASE)


def quiet_turn_steps(run: Run) -> None:
    guide = (HERMES_DIR / "profiles" / "OPERATING.md").read_text()
    turn = guide.split("### A turn", 1)[1].split("###", 1)[0]
    run.step("quiet turn: the guide every bot carries states once, under A turn, that the final reply is the turn's only message",
             guide.count(QUIET_RULE) == 1 and QUIET_RULE in turn, turn.strip()[:300])
    globs = ("profiles/**/*.md", "skills/**/*.md", "cron/*.md", "cron/scripts/*.py", "plugin/**/*.py", "lib/*.py", "bin/*.py")
    files = sorted({path for pattern in globs for path in HERMES_DIR.glob(pattern)})
    files.append(HERMES_DIR.parent / "plugins" / "pstack" / "skills" / "faker-mode" / "SKILL.md")
    found = [f"{path.relative_to(HERMES_DIR.parent)}: {match.group(0)}" for path in files for match in NARRATION.finditer(path.read_text().replace(QUIET_RULE, ""))]
    run.step("quiet turn: no guide, SOUL, skill, cron prompt or kit message asks a bot for an acknowledgment, start line or progress line before its final reply",
             not found and len(files) > 40, "; ".join(found) or f"{len(files)} files")


def skill_steps(run: Run) -> None:
    core = dispatch_skill.core()
    budget = BUDGET["dispatch_skill"]
    jobs = (HERE.parent / "cron" / "project-jobs.md").read_text()
    prompt = re.search(r"^## faker-kit-babysit\n(?:.*\n)*?Prompt: `(.*)`$", jobs, re.M).group(1)
    wake = len(core.encode()) + len(prompt.encode())
    run.step("prompt size: the dispatch SKILL.md every wake loads stays within its byte budget, and with the babysit prompt within the wake budget",
             len(core.encode()) <= budget["core_bytes"] and wake <= budget["babysit_wake_bytes"],
             f"core {len(core.encode())}/{budget['core_bytes']}, wake {wake}/{budget['babysit_wake_bytes']}")
    chief_core = chief_skill.core()
    chief_budget = BUDGET["chief_skill"]
    chief_jobs = (HERMES_DIR / "cron" / "chief-jobs.md").read_text()
    chief_prompts = {name: re.search(rf"^## {name}\n(?:.*\n)*?Prompt: `(.*)`$", chief_jobs, re.M).group(1) for name in ("faker-kit-loop", "faker-kit-digest")}
    chief_wake = {name: len(chief_core.encode()) + len(prompt.encode()) for name, prompt in chief_prompts.items()}
    operating = len((HERMES_DIR / "profiles" / "OPERATING.md").read_bytes())
    run.step("prompt size: the chief skill every loop and chat turn loads, with the loop or digest prompt, and the guide every bot carries stay within their byte budgets",
             len(chief_core.encode()) <= chief_budget["core_bytes"] and chief_wake["faker-kit-loop"] <= chief_budget["loop_wake_bytes"]
             and chief_wake["faker-kit-digest"] <= chief_budget["digest_wake_bytes"] and operating <= BUDGET["operating_bytes"],
             f"core {len(chief_core.encode())}/{chief_budget['core_bytes']}, loop wake {chief_wake['faker-kit-loop']}/{chief_budget['loop_wake_bytes']}, "
             f"digest wake {chief_wake['faker-kit-digest']}/{chief_budget['digest_wake_bytes']}, guide {operating}/{BUDGET['operating_bytes']}")
    chief_named = set(re.findall(r"references/([a-z0-9-]+\.md)", chief_core))
    chief_present = set(chief_skill.reference_names())
    run.step("prompt size: every chief reference file is named in the chief skill, and the skill names no reference that does not exist",
             chief_present == chief_named, f"files {sorted(chief_present)}, named {sorted(chief_named)}")
    rows = dict(re.findall(r"^\| `references/([a-z0-9-]+\.md)` \| (.+) \|$", core, re.M))
    named = set(re.findall(r"(?<!faker-mode's `)references/([a-z0-9-]+\.md)", core))
    present = set(dispatch_skill.reference_names())
    run.step("prompt size: every reference file is named in the dispatch skill's reading table with a condition, and the skill names no reference that does not exist",
             present == set(rows) and named <= present and all(len(condition) > 40 for condition in rows.values()),
             f"files {sorted(present)}, rows {sorted(rows)}, named {sorted(named - present)}")
    gate = (HERE.parent / "cron" / "scripts" / "faker-kit-babysit-gate.py").read_text()
    pointed = set(re.findall(r'"([a-z0-9-]+\.md)"', gate))
    run.step("prompt size: every file the babysit gate tells the bot to read first exists in the dispatch skill's references",
             bool(pointed) and pointed <= present, f"gate names {sorted(pointed - present)} missing")
    skill_folder = {path.name for path in dispatch_skill.SKILL_DIR.iterdir()}
    run.step("prompt size: the dispatch skill folder holds only SKILL.md and references, so the profile's skill link carries every file the skill names",
             skill_folder == {"SKILL.md", "references"}, ", ".join(sorted(skill_folder)))


def prompt_size_scenario(run: Run) -> None:
    quiet_turn_steps(run)
    skill_steps(run)
    for backend in ("claude", "t3code"):
        backend_steps(run, backend)
    notice_steps(run)
