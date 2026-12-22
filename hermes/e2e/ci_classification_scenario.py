from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

PAYMENTS = "The job was not started because recent account payments have failed or your spending limit needs to be increased. Check your billing settings."
CRM = "acme/crm"
CHIEF = "chanh-van"
CI_CASES = ("billing_blocked", "never_started", "queued_over_threshold", "red")
CI_TEXT = {"billing_blocked": "CI billing blocked", "never_started": "CI never started", "queued_over_threshold": "CI queued over threshold", "red": "checks have not all passed (1 failed"}
CI_BYPASSED = {**CI_TEXT, "red": "failed check check"}


def ci_case(run: Run, check_run: Callable[..., dict], kind: str, number: int) -> tuple[list[dict], dict[str, list], str | None]:
    now = datetime.fromtimestamp(run.clock, UTC)
    suite, ident = (200 + number) * 100, str(1000 + number)

    def ago(seconds: float) -> str:
        return (now - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def finished(conclusion: str, began: float, ended: float, note: str) -> tuple[list[dict], dict[str, list], str | None]:
        done = {**check_run("check", suite, conclusion), "id": int(ident), "started_at": ago(began), "completed_at": ago(ended), "output": {"annotations_count": 1}}
        return [done], {ident: [{"message": note}]}, None

    if kind == "billing_blocked":
        return finished("failure", 3, 0, PAYMENTS)
    if kind == "never_started":
        return [], {}, ago(31 * 60)
    if kind == "queued_over_threshold":
        return [{**check_run("check", suite, "", "queued"), "id": int(ident), "created_at": ago(31 * 60)}], {}, None
    return finished("failure", 300, 60, "Process completed with exit code 1.")


def ci_classification_scenario(run: Run, shop_and_crm: Callable[..., None], ready_head: Callable[[int], str], check_run: Callable[..., dict], bed: Callable[[Run], object], project: str) -> None:
    with bed(run):
        shop_and_crm(run, [(31, "Shop change", "feat/shop", "ready")], [(41, "Crm change", "feat/crm", "ready")])
        shop, crm = ready_head(31), ready_head(41)
        now = datetime.fromtimestamp(run.clock, UTC)

        def stamp(seconds: float) -> str:
            return (now - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")

        def put(repo: str, head: str, runs: list[dict], notes: dict | None = None, pushed: float | None = None) -> None:
            def change(state: dict) -> None:
                target = state["alt"][repo] if repo == CRM else state
                target["check_runs"][head] = runs
                target["annotations"].update(notes or {})
                if pushed is not None:
                    target.setdefault("commit_dates", {})[head] = stamp(pushed)
            run.update_gh(change)

        def billed(run_id: int, suite: int) -> dict:
            return {**check_run("check", suite, "failure"), "id": run_id, "started_at": stamp(3), "completed_at": stamp(0), "output": {"annotations_count": 1}}

        def line(number: int = 31) -> str:
            return next((row for row in run.kit("status", bot=project)[1].splitlines() if row.startswith(f"#{number} ")), "")

        notes = {"8": [{"message": PAYMENTS}], "9": [{"message": PAYMENTS}]}
        put("acme/shop", shop, [billed(8, 23100)], notes)
        billing_line, merged = line(), run.kit("merge", "--pr", "31", bot=project)
        run.step("ci: a run that failed in 3 s with the payments annotation reads billing blocked with the quoted cause in status and merge, never as failed checks",
                 'CI billing blocked: "The job was not started because recent account payments have failed' in billing_line and "checks have not all passed" not in billing_line
                 and merged[0] == 1 and "CI billing blocked" in merged[2] and "payments have failed" in merged[2], billing_line + merged[2])
        approved = run.kit("merge", "--pr", "31", "--owner-approved", bot=project, says="merge #31")
        run.step("ci: --owner-approved still merges over a billing-blocked head and prints the class among the bypassed gates",
                 approved[0] == 0 and "CI billing blocked" in approved[1], approved[1] + approved[2])
        run.update_gh(lambda state: (state["merges"].clear(), state["pulls"][0].update(state="open", merged_at=None)))
        put("acme/shop", shop, [{**check_run("check", 23100, "failure"), "id": 8}], notes)
        plain = line()
        run.step("ci: a normal failed run with no startup annotation still reads as failed checks", "checks have not all passed (1 failed" in plain and "CI billing" not in plain, plain)
        put("acme/shop", shop, [{**check_run("check", 23100, "failure"), "id": 8, "started_at": stamp(3), "completed_at": stamp(0), "output": {"annotations_count": 1}}],
            {"8": [{"message": "Process completed with exit code 1."}]})
        quick = line()
        run.step("ci: a fast failure whose annotation is not about the account stays failed", "checks have not all passed (1 failed" in quick and "CI billing" not in quick, quick)
        put("acme/shop", shop, [{**check_run("check", 23100, "", "queued"), "created_at": stamp(7 * 3600)}])
        queued = line()
        waited = run.kit("merge", "--pr", "31", "--wait", "60", bot=project)
        run.step("ci: a run queued for 7 hours reads queued over threshold with its age and merge --wait does not wait on it",
                 "CI queued over threshold: queued 7 h: runner offline or billing" in queued
                 and waited[0] == 1 and "CI queued over threshold" in waited[2] and "still pending after waiting" not in waited[2], queued + waited[2])
        put("acme/shop", shop, [{**check_run("check", 23100, "", "queued"), "created_at": stamp(5 * 60)}])
        fresh = line()
        run.step("ci: a run queued for 5 minutes is only pending", "CI queued" not in fresh and "1 pending" in fresh, fresh)
        put("acme/shop", shop, [{**check_run("check", 23100, "", "in_progress"), "started_at": stamp(45 * 60)}])
        slow = line()
        run.step("ci: a run in progress for 45 minutes is only pending", "CI queued" not in slow and "CI running" not in slow and "1 pending" in slow, slow)
        put("acme/shop", shop, [{**check_run("check", 23100, "", "in_progress"), "started_at": stamp(7 * 3600)}])
        over = line()
        run.step("ci: a run in progress for 7 hours reads running over limit with its age, never queued",
                 "CI running over limit: check check has been running for 7 h, past its time limit" in over and "queued" not in over, over)
        put("acme/shop", shop, [], None, 31 * 60)
        silent = line()
        run.step("ci: a head with no check run 31 minutes after the push reads never started", "CI never started: no check run 31 min after the push" in silent, silent)
        put("acme/shop", shop, [check_run("check", 23100)], None, 31 * 60)
        passed = line()
        run.step("ci: a head whose run succeeded reads ready to merge", passed.endswith("ready to merge"), passed)

        put("acme/shop", shop, [billed(8, 23100)], notes)
        put(CRM, crm, [billed(9, 24100)], notes)
        first = run.kit("loop", "ci", bot=CHIEF)
        causes = json.loads(first[1])["causes"] if first[0] == 0 else []
        run.step("ci: two repositories of one org blocked by the same annotation are one cause with both repositories listed",
                 len(causes) == 1 and causes[0]["org"] == "acme" and causes[0]["kind"] == "billing_blocked" and sorted(causes[0]["repos"]) == [CRM, "acme/shop"], first[1] + first[2])
        waiting = sorted((row["repo"], row["number"], row["title"], row["url"]) for row in causes[0].get("pulls", [])) if causes else []
        run.step("ci: the cause lists each open pull request that waits on it with its repository, number, title and link",
                 waiting == [(CRM, 41, "Crm change", "https://github.com/acme/crm/pull/41"), ("acme/shop", 31, "Shop change", "https://github.com/acme/shop/pull/31")], json.dumps(waiting))
        put(CRM, crm, [check_run("check", 24100)])
        single = run.kit("loop", "ci", bot=CHIEF)
        refused = run.kit("loop", "ci", bot=project)
        run.step("ci: one blocked repository is not a cross-repository cause, and loop ci is the chief's action only",
                 single[0] == 0 and json.loads(single[1])["causes"] == [] and refused[0] == 1 and "not one of" in refused[2], single[1] + refused[2])
