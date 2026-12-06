from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

import yaml
from kanban_scenario import commit_of, head_of
from kanban_visibility_scenario import unit_body

if TYPE_CHECKING:
    from kanban_scenario import Board
    from run_dispatch_e2e import Run

BOOTSTRAP = "ong-xay"
BOT, PROJECT = "aw-bot", "acme-widgets"
OLD, NEW = "acme/acme-widgets", "acme/acme-widgets-next"
REPO_ID = 1472871929


def repo_rename_steps(run: Run, board: Board) -> None:
    bots_file = run.team / "bots.yaml"

    def entry() -> dict:
        return yaml.safe_load(bots_file.read_text())["bots"][BOT]

    def snapshot(labels: bool = True) -> str:
        return json.dumps([bots_file.read_text(), run.gh_now()["labels"] if labels else None, run.gh_now()["hooks"], board.mutations(), (run.team / "briefs").exists()], sort_keys=True)

    def writes() -> list[list[str]]:
        calls = [json.loads(line) for line in run.gh_log.read_text().splitlines()]
        return [c for c in calls if c[:1] == ["label"] or "-X" in c]

    def add(repo: str, *more: str) -> tuple[int, str, str]:
        return run.kit("add-project", repo, "--bot", BOT, "--project", PROJECT, *more, bot=BOOTSTRAP)

    def gh(**change: object) -> None:
        run.update_gh(lambda state: state.update(change))

    guard = run.team / "guard.yaml"
    guard.write_text(guard.read_text().rstrip("\n") + f'\nt3code_projects:\n  {OLD}: "t3-project"\n')
    cards = {k: v["body"] for k, v in board.by_key().items()}
    before_entry = entry()
    gh(repo=NEW, repo_aliases={OLD: NEW, NEW: NEW}, repo_ids={NEW: REPO_ID})
    held, calls = snapshot(), len(writes())

    code, out, err = add(NEW, "--check")
    checked = json.loads(out) if code == 0 else {}
    run.step("repo rename: add-project --check with the renamed repository's canonical name reports the rename (old name, new name, id) and writes nothing",
             code == 0 and checked.get("rename") == {"from": OLD, "to": NEW, "id": REPO_ID, "applied": False} and checked.get("repo") == NEW
             and snapshot() == held and len(writes()) == calls, err.strip() or out[:300])

    code, out, err = add(NEW)
    applied = json.loads(out) if code == 0 else {}
    after = entry()
    run.step("repo rename: without --check bots.yaml holds the canonical name and the bot, project and settings are unchanged",
             code == 0 and after == {**before_entry, "repo": NEW} and applied.get("rename") == {"from": OLD, "to": NEW, "id": REPO_ID, "applied": True}, err.strip() or out[:300])
    run.step("repo rename: the project's cards, sessions and card prefix are untouched, and labels and launch checkout follow the new name",
             {k: v["body"] for k, v in board.by_key().items()} == cards and applied.get("card_prefix") == "AW"
             and {label["repo"] for label in run.gh_now()["labels"][-3:]} == {NEW} and applied.get("launch_checkout", "").endswith("acme__acme-widgets-next/repo"),
             json.dumps([applied.get("card_prefix"), applied.get("launch_checkout")]))
    run.step("repo rename: a guard.yaml key still naming the old repository is not edited, and the owner is told which key to change",
             guard.read_text().count(OLD) == 1 and any("guard.t3code_projects" in line and OLD in line and NEW in line for line in applied.get("next", [])), json.dumps(applied.get("next")))

    held = snapshot(labels=False)
    code, out, err = add(NEW)
    again = json.loads(out) if code == 0 else {}
    run.step("repo rename: a second run with the canonical name changes nothing and says so",
             code == 0 and again.get("rename") == {"changed": False} and snapshot(labels=False) == held, err.strip() or out[:300])
    code, out, err = add(OLD)
    aliased = json.loads(out) if code == 0 else {}
    run.step("repo rename: a stale machine.yaml still naming the old repository resolves to the stored canonical name and changes nothing",
             code == 0 and aliased.get("rename") == {"changed": False} and aliased.get("repo") == NEW and entry()["repo"] == NEW and snapshot(labels=False) == held, err.strip() or out[:300])

    held = snapshot(labels=False)
    other, other_id = "acme/something-else", 42
    gh(repo_ids={NEW: REPO_ID, other: other_id})
    code, out, err = add(other)
    run.step("repo rename: a name that resolves to a different repository id refuses, naming both ids, and changes nothing",
             code == 1 and f"repository id {REPO_ID}" in err and f"repository id {other_id}" in err and NEW in err and other in err and snapshot(labels=False) == held, err.strip())
    gh(unreadable_repos=["acme/vanished"])
    code, out, err = add("acme/vanished")
    run.step("repo rename: a name GitHub cannot resolve refuses, naming it, and changes nothing",
             code == 1 and "acme/vanished cannot be resolved on GitHub" in err and snapshot(labels=False) == held, err.strip())
    gh(unreadable_repos=[], repo_aliases={}, repo_ids={})
    code, out, err = run.kit("add-project", "acme/brand-new", "--bot", "bn-bot", "--project", "brand-new", bot=BOOTSTRAP)
    created = yaml.safe_load(bots_file.read_text())["bots"].get("bn-bot") if code == 0 else None
    run.step("repo rename: a new project with a new repository name still registers as a second project",
             created == {"role": "project", "project": "brand-new", "repo": "acme/brand-new"}, err.strip() or out[:200])


def hook_rename_steps(run: Run) -> None:
    old, new, project = "acme/crm", "acme/crm-next", "crm"
    run.update_gh(lambda state: state.update({"repo": new, "repo_aliases": {old: new, new: new}, "repo_ids": {new: REPO_ID}}))
    urls = sorted(h["config"]["url"] for h in run.gh_now()["hooks"])
    bots_file = run.team / "bots.yaml"
    before = yaml.safe_load(bots_file.read_text())["bots"]["crm-bot"]
    code, out, err = run.kit("add-project", new, "--bot", "crm-bot", "--project", project, bot=BOOTSTRAP)
    done = json.loads(out) if code == 0 else {}
    hooks = done.get("webhooks", [])
    run.step("repo rename: a renamed repository's hook list uses the new name, the existing GitHub hooks are kept as they are, and the routes stay live",
             code == 0 and yaml.safe_load(bots_file.read_text())["bots"]["crm-bot"] == {**before, "repo": new} and hooks and {h["repo"] for h in hooks} == {new}
             and {h["hook"] for h in hooks} == {"unchanged"} and sorted(h["config"]["url"] for h in run.gh_now()["hooks"]) == urls and done.get("webhooks_live") is True
             and done.get("rename", {}).get("from") == old and done["next"] == [], err.strip() or out[:300])


def settle_after_rename_steps(run: Run, board: Board) -> None:
    bots_file = run.team / "bots.yaml"
    kept = bots_file.read_text()
    data = yaml.safe_load(kept)
    data["bots"][BOT]["repo"] = OLD
    bots_file.write_text(yaml.safe_dump(data))
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.clock))
    landed = {**run.pull(731, head_of(731)), "body": "Unit: rn-landed\n\nChange", "state": "closed", "merged_at": "2026-10-10T00:00:00Z", "merge_commit_sha": commit_of(731)}
    live = {**run.pull(732, head_of(732)), "body": "Unit: rn-live\n\nChange"}
    foreign = {**run.pull(733, head_of(733)), "body": "Unit: rn-fork\n\nChange", "head_repo": "someone/acme-widgets-next"}
    run.update_gh(lambda state: (state.update(repo=NEW, repo_aliases={OLD: NEW, NEW: NEW}, repo_ids={NEW: REPO_ID}), state["pulls"].extend([landed, live, foreign]),
                                 state.setdefault("commit_dates", {}).update({p["head"]: stamp for p in (landed, live, foreign)})))
    for unit in ("rn-landed", "rn-live"):
        assert run.kit("loop", "unit", unit, "--title", f"Widgets {unit}", bot=BOT)[0] == 0
    code, out, err = run.kit("loop", "reconcile", bot=BOT)
    report = json.loads(out) if code == 0 else {}
    states = {name: str(board.by_key()[f"faker-kit:{PROJECT}:{name}"]["body"]) for name in ("rn-landed", "rn-live")}
    run.step("repo rename: with bots.yaml still naming the old repository, a unit whose pull request merged under the new name settles on the first reconcile and nothing is unreadable",
             code == 0 and "State: merged" in states["rn-landed"] and "PRs: 731" in states["rn-landed"] and report.get("unreadable") == 0
             and "State: merged" not in states["rn-live"], err.strip() or out[:300])
    code, out, err = run.kit("status", bot=BOT)
    run.step("repo rename: with the old name configured, the open unit pull request is found, and a pull request from a fork of the renamed repository is still not one of ours",
             code == 0 and "#732" in out and "#733" not in out, err.strip() or out[:300])
    bots_file.write_text(kept)
    run.update_gh(lambda state: state.update(repo_aliases={}, repo_ids={}))


def settle_without_unit_line_steps(run: Run, board: Board) -> None:
    link = "https://claude.ai/code/session_"
    cards = {"by-link": f"Session: {link}01LinkOwner", "by-branch": f"Branch: claude/by-branch-x1@{head_of(742)[:12]}",
             "twin-a": f"Session: {link}01SharedLink", "twin-b": f"Session: {link}01SharedLink", "by-label": f"Session: {link}01NoLabel"}
    for unit, line in cards.items():
        body = unit_body(unit).replace("faker-kit:shop:", f"faker-kit:{PROJECT}:").replace("Project: shop", f"Project: {PROJECT}").replace("Bot: meo-beo", f"Bot: {BOT}")
        board.add_card(f"faker-kit:{PROJECT}:{unit}", unit, f"{body}\n{line}", assignee=BOT)
        board.edit_card(f"faker-kit:{PROJECT}:{unit}", outcome_contract=json.dumps({"kind": "merged_pr", "repo": NEW}))
    landed = {"state": "closed", "merged_at": "2026-10-10T00:00:00Z"}
    pulls = [{**run.pull(n, head_of(n)), **landed, "merge_commit_sha": commit_of(n), "body": body, **more} for n, body, more in (
        (741, f"A change\n\n{link}01LinkOwner", {}), (742, "A change", {"branch": "claude/by-branch-x1"}),
        (743, f"A change\n\n{link}01SharedLink", {}), (744, f"A change\n\n{link}01NoLabel", {"labels": []}))]
    run.update_gh(lambda state: state["pulls"].extend(pulls))
    code, _, err = run.kit("loop", "reconcile", bot=BOT)
    bodies = {unit: str(board.by_key()[f"faker-kit:{PROJECT}:{unit}"]["body"]) for unit in cards}
    run.step("a merged pull request with no Unit line settles the one unit whose card records its session link or branch, and nothing when units share the link or the label is missing",
             code == 0 and {unit for unit, body in bodies.items() if "State: merged" in body} == {"by-link", "by-branch"}
             and "PRs: 741" in bodies["by-link"] and "PRs: 742" in bodies["by-branch"], err.strip() or json.dumps(bodies)[:600])
