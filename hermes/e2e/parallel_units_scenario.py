from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from kanban_scenario import BOT, PROJECT, Board, commit_of, head_of, json_of
from pickup_scenario import card_body, cron
from t3code_scenario import seed_catalog

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

GOAL = "Add a keyboard shortcut for the search box and cover it in the shop tests"
DECISIONS = "shortcut is slash; no settings page"
SESSION = "https://claude.ai/code/session_01E2Eabc"
T3_PROJECT = "proj-shop"
SCALE = {"FAKER_KIT_GH_RETRY_SCALE": "0.05"}
UNITS = 20


def parallel_units_scenario(run: Run) -> None:
    guard = run.team / "guard.yaml"
    board = Board(run)
    seed_catalog(run, BOT)
    (run.team / "kanban-cutover.json").write_text(json.dumps({"at": run.clock, "board": "default", "parts": [], "units": {}}))

    def project(*argv: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT, tool=cron, env=env)

    def machine(per_project: int | None = None, t3code: int | None = None, total: int = 500) -> None:
        text = re.sub(r"^max_in_flight_\w+:.*\n", "", guard.read_text(), flags=re.M)
        wanted = {"max_in_flight_total": total, "max_in_flight_per_project": per_project, "max_in_flight_t3code": t3code}
        lines = [f"{name}: {value}" for name, value in wanted.items() if value is not None]
        guard.write_text(text.replace("version: 2\n", "version: 2\n" + "\n".join(lines) + "\n", 1))

    def repository(config: dict) -> None:
        run.update_gh(lambda st: st["files"].__setitem__(".agents/dispatch.json", json.dumps(config)))

    def key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def add(unit: str, status: str = "ready", added: float = 5.0) -> str:
        return board.add_card(key(unit), unit, card_body(unit, GOAL, DECISIONS, added), BOT, status)

    def launch(unit: str, touches: str | None = None, *flags: str, mac: bool = False) -> tuple[int, str, str]:
        line = f"TOUCHES: {touches}\n" if touches is not None else ""
        routed = "NEEDS-MAC-TEST: yes e2e fixture\n" if mac else ""
        return project("launch", "--brief-file", str(run.brief(f"{unit}.md", f"/faker-mode\nbuild {unit}\n{line}{routed}")), *flags)

    def claimed(result: tuple[int, str, str]) -> bool:
        return result[0] == 0 and json_of(result).get("card", {}).get("claim") == "claimed"

    def card(unit: str) -> dict:
        return board.by_key()[key(unit)]

    def finish(units: list[str]) -> None:
        for unit in units:
            board.edit_card(key(unit), status="done")

    def gh_calls() -> int:
        return len(run.gh_log.read_text().splitlines())

    switched = run.kit("pickup", "on", bot=None, tool=cron)[0]
    run.step("parallel units: pickup is on for the owner and nothing runs yet", switched == 0 and json_of(project("pickup", "status")).get("running_total") == 0, "pickup on")

    repository({"max_in_flight": 1})
    machine(per_project=UNITS)
    cloud = [f"c-{i}" for i in range(1, UNITS + 2)]
    for index, name in enumerate(cloud):
        add(name, added=float(index))
    results = [launch(name) for name in cloud[:UNITS]]
    twenty_first = launch(cloud[UNITS])
    status = json_of(project("pickup", "status"))
    run.step("parallel units: with the machine's max_in_flight_per_project at 20 and a dispatch.json that says 1, 20 units launch and claim, and the 21st is refused naming 20 of 20 unit cards "
             "and claiming nothing",
             all(claimed(r) for r in results) and twenty_first[0] != 0 and "20 of 20 unit cards" in twenty_first[2] and card(cloud[UNITS])["status"] == "ready"
             and status.get("per_project") == 20 and status.get("per_project_source") == "machine" and status.get("running") == 20 and status.get("free_slots") == 0,
             twenty_first[2].strip()[:200])
    run.step("parallel units: the repository file that still says max_in_flight 1 is ignored with one notice per launch and is never written",
             all(str(json_of(r).get("notice")).count("still sets max_in_flight; it is ignored and needs no edit") == 1 for r in results)
             and not any("-X" in line and "dispatch.json" in line for line in run.gh_log.read_text().splitlines()), str(json_of(results[0]).get("notice"))[:160])
    machine()
    default = launch(cloud[UNITS])
    shown = json_of(project("pickup", "status"))
    run.step("parallel units: with the machine line left out the default of 50 applies (source default) and the 21st launches",
             claimed(default) and shown.get("per_project") == 50 and shown.get("per_project_source") == "default", default[2].strip()[:160])
    finish(cloud)

    machine()
    pairs = {"o-a": "src/api/, docs/*.md", "o-b": "src/api/users.py", "o-c": "web/", "o-d": None, "o-e": "docs/guide.md", "o-f": "docs/*.md", "o-g": "src/apix/"}
    for name in pairs:
        add(name)
    first = launch("o-a", pairs["o-a"])
    second = launch("o-b", pairs["o-b"])
    disjoint, bare = launch("o-c", pairs["o-c"]), launch("o-d")
    by_glob, both_globs, sibling = launch("o-e", pairs["o-e"]), launch("o-f", pairs["o-f"]), launch("o-g", pairs["o-g"])
    a_id = card("o-a")["id"]
    run.step("parallel units: a unit whose TOUCHES sit inside a running unit's folder is refused naming that unit and 'wait for its PR or change the paths', and its card stays ready",
             claimed(first) and "Touches: src/api, docs/*.md" in card("o-a")["body"] and second[0] != 0 and "running unit o-a" in second[2]
             and f"card {a_id}" in second[2] and "wait for its PR or change the paths" in second[2] and card("o-b")["status"] == "ready", second[2].strip()[:240])
    run.step("parallel units: a glob in either unit is compared the same way, so docs/guide.md meets docs/*.md and two globs on docs/ meet, while src/apix/ is not inside src/api/",
             by_glob[0] != 0 and "running unit o-a" in by_glob[2] and both_globs[0] != 0 and "running unit o-a" in both_globs[2] and claimed(sibling),
             f"{by_glob[2].strip()[:100]} {both_globs[2].strip()[:100]}")
    run.step("parallel units: disjoint TOUCHES and a unit with no TOUCHES line run beside the first",
             claimed(disjoint) and claimed(bare) and "Touches" not in card("o-d")["body"], disjoint[2].strip()[:160])
    checked = launch("o-b", pairs["o-b"], "--check")
    run.step("parallel units: launch --check prints the overlap refusal beside the other refusals and starts and claims nothing",
             json_of(checked).get("ok") is False and json_of(checked).get("started") is False and "running unit o-a" in checked[1] and card("o-b")["status"] == "ready",
             (checked[1] + checked[2]).strip()[:200])
    finish(["o-a"])
    released = launch("o-b", pairs["o-b"])
    run.step("parallel units: when the first unit finishes its hold is released and the second launches",
             claimed(released) and "Touches: src/api/users.py" in card("o-b")["body"], released[2].strip()[:160])
    bad_lines = {"an absolute path": "/etc/passwd", "a path that climbs": "src/../secrets", "an empty value": "", "eleven paths": ", ".join(f"p{i}/" for i in range(11))}
    problems = {}
    for index, (label, value) in enumerate(bad_lines.items()):
        add(f"o-h{index}")
        problems[label] = launch(f"o-h{index}", value)
    add("o-twice")
    twice = project("launch", "--brief-file", str(run.brief("o-twice.md", "/faker-mode\nbuild it\nTOUCHES: a/\nTOUCHES: b/\n")))
    run.step("parallel units: a malformed TOUCHES line is ignored with a notice that names the format, and two lines are joined with a notice; both launch",
             all(claimed(result) and "TOUCHES: line is ignored" in str(json_of(result).get("notice")) and "optional line" in str(json_of(result).get("notice")) for result in problems.values())
             and claimed(twice) and "2 TOUCHES: lines; their paths are joined" in str(json_of(twice).get("notice")) and "Touches: a, b" in card("o-twice")["body"]
             and all("Touches" not in card(f"o-h{index}")["body"] for index in range(len(bad_lines))), json.dumps({k: str(json_of(v).get("notice"))[:70] for k, v in problems.items()}))
    add("o-twice-meets")
    meets = project("launch", "--brief-file", str(run.brief("o-twice-meets.md", "/faker-mode\nbuild it\nTOUCHES: x/\nTOUCHES: b/sub/\n")))
    run.step("parallel units: the joined paths of several TOUCHES lines still meet a running unit's, so the unit is refused naming it and the card stays ready",
             meets[0] != 0 and "running unit o-twice" in meets[2] and "wait for its PR or change the paths" in meets[2] and "drop b/sub from the line" in meets[2]
             and card("o-twice-meets")["status"] == "ready", meets[2].strip()[:240])
    finish(["o-b", "o-c", "o-d", "o-g", "o-twice", *(f"o-h{index}" for index in range(len(bad_lines)))])

    repository({"max_in_flight": 1, "t3code": {"project": T3_PROJECT, "max_in_flight": 1}})
    machine(per_project=2, t3code=4)
    threads = [f"t-{i}" for i in range(1, 6)]
    for name in threads:
        add(name)
    started = [launch(name, mac=True) for name in threads[:4]]
    fifth = launch(threads[4], mac=True)
    printed = [json_of(r) for r in started]
    run.step("parallel units: with a dispatch.json that says max_in_flight 1 and yes briefs, 4 T3 threads launch under the machine's cap of 4 and claim their cards marked Backend t3code, "
             "and the 5th is refused naming 4 of 4",
             all(claimed(r) and p.get("backend") == "t3code" and p["call"]["tool"].endswith("t3_thread_launch") for r, p in zip(started, printed, strict=True))
             and all("Backend: t3code" in card(name)["body"] for name in threads[:4]) and fifth[0] != 0 and "4 of 4 T3 Code unit cards" in fifth[2]
             and "still sets max_in_flight and t3code max_in_flight" in str(printed[0].get("notice")) and card(threads[4])["status"] == "ready", fifth[2].strip()[:200])
    repository({"backend": "claude"})
    add("c-beside")
    add("c-second")
    beside = launch("c-beside")
    second_cloud = launch("c-second")
    after = json_of(project("pickup", "status"))
    run.step("parallel units: cloud units are counted apart from T3 threads, so a cloud unit launches beside the 4 threads, and the 2 per project of the machine counts only cloud units",
             claimed(beside) and claimed(second_cloud) and after.get("running") == 2 and after.get("running_t3code") == 4 and after.get("running_t3code_total") == 4
             and after.get("t3code_cap") == 4 and after.get("free_slots_t3code") == 0 and after.get("per_project") == 2 and after.get("free_slots") == 0,
             json.dumps({k: after.get(k) for k in after if "t3" in k or "running" in k or "free" in k}))
    owner_view = json_of(run.kit("pickup", "status", "--no-job", bot=None, tool=cron))
    run.step("parallel units: pickup status for the owner prints the T3 cap and the running T3 threads per project beside the cloud numbers",
             owner_view.get("t3code_cap") == 4 and owner_view.get("running_t3code") == {PROJECT: 4} and owner_view.get("running_t3code_total") == 4 and owner_view.get("running") == {PROJECT: 2},
             json.dumps({k: owner_view.get(k) for k in owner_view if "t3" in k or "running" in k}))
    machine(per_project=2, t3code=2)
    repository({"t3code": {"project": T3_PROJECT}})
    lower = launch(threads[4], mac=True)
    run.step("parallel units: a machine cap lowered to 2 refuses the next T3 thread naming 4 of 2, and a cap left out is the default of 4",
             lower[0] != 0 and "4 of 2 T3 Code unit cards" in lower[2] and json_of(project("pickup", "status")).get("t3code_cap_source") == "machine", lower[2].strip()[:200])
    machine(per_project=2)
    run.step("parallel units: with the T3 line left out the cap is 4 from the default, and a fifth thread is refused", json_of(project("pickup", "status")).get("t3code_cap_source") == "default"
             and "4 of 4 T3 Code unit cards" in launch(threads[4], mac=True)[2], "default 4")
    finish([*threads, "c-beside", "c-second"])

    repository({"forbidden_paths": ["infra/"]})
    machine()
    for index in range(UNITS):
        unit, number = f"p-{index}", 300 + index
        run.update_gh(lambda st, unit=unit, number=number: st["pulls"].append({**run.pull(number, head_of(number)), "body": f"Unit: {unit}\n\nChange for {unit}"}))
        board.add_card(key(unit), unit, card_body(unit, GOAL, DECISIONS, 100.0 + index, fields={"PRs": str(number), "Backend": "t3code" if index < 4 else "claude"},
                                                  repeated=(("Session", SESSION),)), BOT, "ready")
        board.leave_claim(key(unit), url=f"https://github.com/acme/shop/pull/{number}", head=head_of(number), commit=commit_of(number))
    counts: dict[str, int] = {}
    for label, argv in (("status", ("status",)), ("pickup status", ("pickup", "status", "--no-job")), ("loop reconcile", ("loop", "reconcile")), ("loop check", ("loop", "check"))):
        before = gh_calls()
        result = project(*argv)
        counts[label] = gh_calls() - before
        run.step(f"parallel units: {label} over {UNITS} running units with an open pull request each finishes", result[0] in (0, 4), f"{counts[label]} gh calls")
    run.step(f"parallel units: gh REST calls per pass at {UNITS} fake running units, measured from the fake gh's call log: " + ", ".join(f"{k} {v}" for k, v in counts.items()),
             all(v >= 0 for v in counts.values()) and counts["pickup status"] == 0, json.dumps(counts))

    page = "repos/acme/shop/pulls"
    flaky = project("status", env=SCALE)
    run.step("parallel units: a status that reads GitHub while GitHub is healthy answers and sets the baseline", flaky[0] == 0, flaky[2].strip()[:120])

    def limited(config: dict | None) -> tuple[tuple[int, str, str], int]:
        run.update_gh(lambda st: st.__setitem__("rate_limit", config) if config else st.pop("rate_limit", None))
        result = project("status", env=SCALE)
        return result, int((run.gh_now().get("rate_limit") or {}).get("served", 0))

    for label, config, served, good, needle in (
        ("a 429 answered once then 200", {"route": page, "exact": True, "status": 429, "failures": 1, "message": "API rate limit exceeded"}, 1, True, ""),
        ("a secondary rate limit 403 answered once then 200", {"route": page, "exact": True, "status": 403, "failures": 1, "message": "You have exceeded a secondary rate limit"}, 1, True, ""),
        ("a 403 that is not a rate limit, forever", {"route": page, "exact": True, "status": 403, "failures": -1, "message": "Resource not accessible by integration"}, 1, False,
         "Resource not accessible"),
        ("a 429 forever", {"route": page, "exact": True, "status": 429, "failures": -1, "message": "API rate limit exceeded"}, 4, False, "rate limiting this login"),
        ("a 429 that says Retry-After 3600", {"route": page, "exact": True, "status": 429, "failures": -1, "retry_after": 3600, "message": "API rate limit exceeded"}, 1, False,
         "gave up after 1 attempts"),
    ):
        result, calls = limited(config)
        run.step(f"parallel units: gh {label}: the listing is asked {served} time(s) before the command {'answers' if good else 'surfaces the error'}, with a bounded wait",
                 calls == served and (result[0] == 0) == good and needle in result[1] + result[2], f"{calls} limited answers, exit {result[0]}, {(result[1] + result[2]).strip()[:140]}")
    limited(None)
