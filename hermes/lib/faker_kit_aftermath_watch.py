from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace

import faker_kit_ci_red as red
from faker_kit_aftermath import (
    MAX_STEPS,
    REVERT_BRANCH_PREFIX,
    Act,
    Check,
    Did,
    Facts,
    Landing,
    Main,
    Move,
    Need,
    Phase,
    Pull,
    Result,
    Revert,
    Store,
    Tip,
    advance,
    classify,
    revert_line,
    revert_unit,
    shown,
)
from faker_kit_conflicts import told_key
from faker_kit_gh import Gh, Refused, scrub
from faker_kit_merge import PR_LABEL, from_fork, instant

KIT_OWNED = True

SHA = re.compile(r"\A[0-9a-f]{40}\Z")
COMPARE_FILE_LIMIT = 300
TRANSIENT = re.compile(r"HTTP (?:5[0-9]{2}|429)|did not answer within|rate limiting", re.IGNORECASE)
TITLE_CHARS = 120


@dataclass(frozen=True)
class Hooks:
    prepare: Callable[[str, str, int], None]
    trace: Callable[[Landing], None]


@dataclass
class Aftermath:
    gh: Gh
    store: Store
    base: red.BaseRed
    now: float
    dry_run: bool
    hooks: Hooks
    records: dict[tuple[str, int], Landing] = field(default_factory=dict)
    others: list[Landing] = field(default_factory=list)
    branch: str = ""

    def run(self) -> tuple[list[dict], list[str]]:
        rows: list[dict] = []
        with self.store.locked():
            held = self.store.read()
            self.records = {item.key: item for item in held if item.repo == self.gh.repo}
            self.others = [item for item in held if item.repo != self.gh.repo]
            for key in sorted(self.records, key=lambda k: k[1]):
                rows.append(self.settle(key))
        return rows, [told_key(item.pr, item.merge_commit) for item in self.records.values() if item.merge_commit]

    def flush(self) -> None:
        if not self.dry_run:
            self.store.write([*self.others, *self.records.values()])

    def settle(self, key: tuple[str, int]) -> dict:
        landing = self.records[key]
        row = {"pr": landing.pr, "head": landing.merge_commit, "decision": "aftermath", "action": "none", "unit": landing.unit, "phase": landing.phase.value}
        try:
            return self.step(self.resolved(landing), row)
        except Refused as err:
            return {**row, "action": "unreadable", "reason": scrub(str(err))[:160]}

    def resolved(self, landing: Landing) -> Landing:
        if landing.merge_commit and landing.parent:
            return landing
        commit = str(self.gh.pull(landing.pr).get("merge_commit_sha") or "")
        parents = self.gh.commit(commit).get("parents") if SHA.match(commit) else None
        parent = str(parents[0].get("sha") or "") if isinstance(parents, list) and parents and isinstance(parents[0], dict) else ""
        if not SHA.match(commit) or not SHA.match(parent):
            raise Refused(f"GitHub does not report the merge commit of #{landing.pr} and the commit before it yet")
        return self.keep(replace(landing, merge_commit=commit, parent=parent))

    def keep(self, landing: Landing) -> Landing:
        self.records[landing.key] = landing
        self.flush()
        return landing

    def step(self, landing: Landing, row: dict) -> dict:
        facts, note = Facts(), ""
        for _ in range(MAX_STEPS):
            move = advance(landing, facts, self.now)
            if move.need is not Need.NONE:
                facts = self.read(move.need, landing, facts)
                continue
            note = move.note or note
            if move.record is None:
                self.records.pop(landing.key, None)
                self.flush()
                return {**row, "action": "dropped", "reason": note}
            landing = self.keep(move.record)
            if move.act is Act.NONE:
                break
            if self.dry_run:
                return {**row, "action": f"would {move.act.value}", "reason": note, "phase": landing.phase.value}
            facts = self.execute(move, landing)
        return self.report(landing, row, note)

    def report(self, landing: Landing, row: dict, note: str) -> dict:
        row = {**row, "phase": landing.phase.value, "reason": note}
        if landing.phase is Phase.REVERTING and landing.prepared:
            url = f"https://github.com/{self.gh.repo}/pull/{landing.revert_pr}"
            return {**row, "action": "revert-opened", "revert": landing.revert_pr, "line": revert_line(landing, url)}
        if landing.phase is Phase.HANDOVER:
            return {**row, **self.base.broken(landing.pr, landing.merge_commit, list(landing.blamed), self.default_branch(), landing.note)}
        return row

    def default_branch(self) -> str:
        self.branch = self.branch or self.gh.default_branch()
        return self.branch

    def checks(self, sha: str) -> tuple[Check, ...]:
        return classify(self.gh.check_runs(sha), self.gh.head_runs(sha))

    def read(self, need: Need, landing: Landing, facts: Facts) -> Facts:
        if need is Need.MERGE:
            return replace(facts, merge=self.checks(landing.merge_commit))
        if need is Need.PARENT:
            return replace(facts, parent=self.checks(landing.parent))
        if need is Need.TIP:
            return replace(facts, tip=self.tip(landing, facts))
        if need is Need.FILES:
            return replace(facts, files=tuple(self.gh.pull_files(landing.pr)))
        if need is Need.REVERT:
            return replace(facts, looked=True, revert=self.find_revert(landing))
        return replace(facts, main=self.main(landing))

    def newest(self) -> str:
        sha = str(self.gh.commit(self.default_branch()).get("sha") or "")
        if not SHA.match(sha):
            raise Refused(f"GitHub reports no newest commit of {self.default_branch()}")
        return sha

    def tip(self, landing: Landing, facts: Facts) -> Tip:
        sha = self.newest()
        if sha == landing.merge_commit:
            return Tip(sha, facts.merge if facts.merge is not None else self.checks(sha), ())
        rows = self.gh.compare_files(landing.merge_commit, sha)
        later = None if len(rows) >= COMPARE_FILE_LIMIT else tuple(str(row[key]) for row in rows for key in ("filename", "previous_filename") if row.get(key))
        return Tip(sha, self.checks(sha), later)

    def main(self, landing: Landing) -> Main:
        unit = (self.base.fix.unit if self.base.fix else "") or ("a new fix-main unit" if self.base.told else "")
        newest = {check.name: check.result for check in self.checks(self.newest()) if check.test}
        return Main(unit, bool(landing.blamed) and all(newest.get(name) is Result.PASSED for name in landing.blamed))

    def find_revert(self, landing: Landing) -> Revert | None:
        if landing.revert_pr:
            return self.revert_of(self.gh.pull(landing.revert_pr))
        prefix = f"{REVERT_BRANCH_PREFIX}{landing.pr}-"

        def older(items: list[dict]) -> bool:
            return any((made := instant(item.get("created_at"))) is not None and made.timestamp() < landing.at - 60 for item in items)

        said = re.compile(rf"Reverts {re.escape(self.gh.repo)}#{landing.pr}(?![0-9])")
        for pull in self.gh.pulls_newest_first(older):
            named = str((pull.get("head") or {}).get("ref") or "").startswith(prefix) or bool(said.match(str(pull.get("body") or "")))
            if named and not from_fork(pull):
                return self.revert_of(pull)
        return None

    @staticmethod
    def revert_of(pull: dict) -> Revert:
        state = Pull.MERGED if pull.get("merged_at") else Pull.OPEN if pull.get("state") == "open" else Pull.CLOSED
        return Revert(int(pull["number"]), state)

    def execute(self, move: Move, landing: Landing) -> Facts:
        refused = Facts(looked=move.act is Act.REVERT, did=Did.REFUSED)
        try:
            if move.act is Act.RERUN:
                for run in landing.runs:
                    self.gh.rerun_failed_jobs(run)
            elif move.act is Act.REVERT:
                number = self.gh.revert_pull(str(self.gh.pull(landing.pr).get("node_id") or ""))
                return Facts(looked=True, revert=Revert(number, Pull.OPEN), did=Did.DONE)
            elif move.act is Act.PREPARE:
                self.prepare(landing)
            else:
                self.hooks.trace(landing)
        except Refused as err:
            if TRANSIENT.search(str(err)):
                raise
            return refused
        return Facts(did=Did.DONE)

    def prepare(self, landing: Landing) -> None:
        unit = revert_unit(landing.pr)
        title = re.sub(r"[^ -~]", "?", landing.title)[:TITLE_CHARS]
        body = f"Unit: {unit}\n\nTakes out #{landing.pr} ({title}): its merge commit broke {shown(landing.blamed)} on the default branch, and the failure came back on a rerun."
        self.gh.set_pull_body(landing.revert_pr, body)
        self.gh.add_label(landing.revert_pr, PR_LABEL)
        self.hooks.prepare(unit, f"Take out the change of #{landing.pr}", landing.revert_pr)
