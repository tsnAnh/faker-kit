from __future__ import annotations

import json
from typing import TYPE_CHECKING

import yaml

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
