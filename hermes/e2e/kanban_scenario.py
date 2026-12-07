from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

FAKE_KANBAN = r'''
def kanban_batch():
    import io, contextlib
    global args
    if os.environ.get("E2E_HERMES_NO_BATCH"):
        print("hermes kanban: error: argument kanban_action: invalid choice: 'batch'", file=sys.stderr)
        sys.exit(2)
    requests, replies = sys.stdin, sys.stdout
    board = args[args.index("--board") + 1] if "--board" in args else "default"
    for line in requests:
        request = json.loads(line)
        args = ["kanban", "--board", board, *request["args"]]
        with (root / "hermes-calls.log").open("a") as log:
            log.write(json.dumps((["-p", profile] if profile != "default" else []) + args) + "\n")
        out, err, code = io.StringIO(), io.StringIO(), 0
        sys.stdin = io.StringIO(request["stdin"] or "")
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                kanban_main()
        except SystemExit as stop:
            code = stop.code or 0
        finally:
            sys.stdin = requests
        if os.environ.get("E2E_BATCH_DROP_WRITE") and request["args"][0] in ("create", "link", "edit", "claim", "heartbeat", "reclaim", "evidence", "complete", "archive",
                                                                            "block", "schedule", "unblock"):
            os._exit(0)
        replies.write(json.dumps({"code": code, "stdout": out.getvalue(), "stderr": err.getvalue()}) + "\n")
        replies.flush()


def kanban_main():
    import fcntl, os, re, sys
    state_path = root / "kanban-state.json"
    exclusive = open(root / "kanban-state.lock", "w")
    fcntl.flock(exclusive, fcntl.LOCK_EX)
    st = json.loads(state_path.read_text())
    rest = args[1:]
    if rest[:1] == ["--board"]:
        rest = rest[2:]
    verb, rest = rest[0], rest[1:]

    def save():
        state_path.write_text(json.dumps(st))

    def die(message, code=1):
        save()
        print(message, file=sys.stderr)
        sys.exit(code)

    def opts(tokens):
        found, positional, i = {}, [], 0
        while i < len(tokens):
            token = tokens[i]
            if token == "--":
                positional += tokens[i + 1:]
                break
            if token == "--json" and tokens[:1] != ["add"] and "--kind" not in tokens:
                found["--json"], i = True, i + 1
            elif token.startswith("--") and token not in ("--archived", "--force"):
                found[token], i = tokens[i + 1], i + 2
            elif token.startswith("--"):
                found[token], i = True, i + 1
            else:
                positional.append(token)
                i += 1
        return found, positional

    def task(ident):
        return next((t for t in st["tasks"] if t["id"] == ident), None)

    def parents_of(ident):
        return [p for p, c in st["links"] if c == ident]

    def waiting(found):
        return found["status"] == "ready" and any((task(p) or {}).get("status") != "done" for p in parents_of(found["id"]))

    def view(found):
        return {**found, "status": "todo"} if waiting(found) else found

    allowed = {"boards", "list", "show", "create", "link", "edit", "claim", "heartbeat", "reclaim", "evidence", "complete", "archive", "block", "schedule", "unblock"}
    clock = float(os.environ.get("E2E_CLOCK", "1"))
    for run in st["runs"]:
        expires = run.get("claim_expires")
        silent = st.get("no_heartbeat_after")
        quiet = bool(silent) and clock - max(run.get("last_heartbeat_at") or 0, run["started_at"]) >= silent
        if run["ended_at"] is None and ((isinstance(expires, (int, float)) and expires < clock) or quiet):
            stale = next((t for t in st["tasks"] if t["id"] == run["task_id"]), None)
            run["ended_at"], run["status"] = clock, "reclaimed"
            if stale is not None and stale["status"] == "running":
                stale["status"] = "ready"
            st.setdefault("events", []).append({"task_id": run["task_id"], "kind": "reclaimed", "run_id": run["id"], "created_at": clock,
                                                "payload": {"stale_lock": f"external:{run['profile']}:{run['id']}"}})
    if verb not in allowed or (verb == "boards" and rest[:1] != ["list"]):
        die(f"kanban: refused verb {verb}", 2)
    if verb == "boards":
        if st.get("boards_fail"):
            die("database is locked")
        print(json.dumps([{"slug": "default", "dispatch_mode": st["dispatch_mode"], "archived": False}]))
        return
    reading = verb in ("list", "show") or (verb == "evidence" and rest[:1] == ["list"])
    if not reading:
        st["mutations"] += 1
        if st.get("fail_at") == st["mutations"]:
            st["fail_at"] = None
            die("database is locked")
    if verb == "list":
        shown = [view(t) for t in st["tasks"] if "--archived" in rest or t["status"] != "archived"]
        print(json.dumps(shown))
    elif verb == "show":
        found = task(rest[0])
        if found is None:
            die("no such task")
        if found["id"] in st.get("show_fail", []):
            die("database is locked")
        print(json.dumps({"task": view(found), "parents": parents_of(found["id"]), "children": [c for p, c in st["links"] if p == found["id"]], "comments": [],
                          "events": [e for e in st.get("events", []) if e["task_id"] == found["id"]],
                          "runs": [r for r in st["runs"] if r["task_id"] == found["id"]], "latest_summary": None}))
    elif verb == "create":
        found, positional = opts(rest)
        key = found["--idempotency-key"]
        if "--force" in found or "--body-file" not in found or found["--body-file"] != "-":
            die("create needs --body-file -", 2)
        body = sys.stdin.read()
        existing = next((t for t in st["tasks"] if t["status"] != "archived" and t.get("idempotency") == key), None)
        if existing is None:
            if found.get("--completion-contract", "").startswith("fleet-ci:") and not found.get("--assignee"):
                die("fleet-ci needs an assignee")
            kind = json.loads(found["--outcome-contract"])["kind"]
            if kind not in ("merged_pr", "built_artifact", "installed_app", "other"):
                die("bad outcome contract")
            existing = {"id": f"t_{st['next']}", "title": positional[0], "body": body, "assignee": found.get("--assignee"), "status": "ready", "created_by": found.get("--created-by"),
                        "completion_contract": found.get("--completion-contract"), "outcome_contract": found["--outcome-contract"], "result": None, "idempotency": key}
            st["next"] += 1
            st["tasks"].append(existing)
            marker = Path(os.environ["FAKER_KIT_HOME"]) / "kanban-cutover.json"
            st["creates"].append({"key": key, "marker_present": marker.exists(), "profile": profile})
        shown = dict(existing)
        shown.pop("idempotency")
        print(json.dumps(shown))
    elif verb == "link":
        parent, child = rest[0], rest[1]
        if task(parent) is None or task(child) is None:
            die("no such task")
        if [parent, child] not in st["links"]:
            st["links"].append([parent, child])
    elif verb == "edit":
        found = task(rest[0])
        if found is None:
            die("no such task")
        if "--title" in rest:
            found["title"] = rest[rest.index("--title") + 1]
        if "--body" in rest:
            found["body"] = rest[rest.index("--body") + 1]
    elif verb == "archive":
        found = task(rest[0])
        if found is None:
            die("no such task")
        found["status"] = "archived"
    elif verb == "claim" and task(rest[0]) is not None and task(rest[0])["assignee"] == profile and (task(rest[0])["status"] == "done" or rest[0] in st.get("done_before_claim", [])):
        found = task(rest[0])
        found["status"] = "done"
        if found["id"] not in st.get("merged_bound", []):
            die(f"cannot claim {found['id']}: status=done, and no merged pull request is bound to it, so there is nothing to accept again")
        print(json.dumps({"task_id": found["id"], "status": "done", "already_done": True, "run_id": None}))
    elif verb == "claim":
        found = task(rest[0])
        if found is None or found["assignee"] != profile or view(found)["status"] != "ready":
            die(f"cannot claim {rest[0]}: status={view(found)['status'] if found else 'unknown'}; another claimant holds it or it is not ready")
        claim_opts, _ = opts(rest[1:])
        ttl = int(claim_opts.get("--ttl", 900))
        run_id = len(st["runs"]) + 1
        st["runs"].append({"id": run_id, "task_id": found["id"], "profile": profile, "started_at": clock, "ended_at": None, "ttl": ttl,
                           "claim_expires": clock + ttl, "last_heartbeat_at": None, "session": claim_opts.get("--session")})
        found["status"] = "running"
        open_now = len([r for r in st["runs"] if r["task_id"] == found["id"] and r["ended_at"] is None])
        st.setdefault("peak", {})[found["id"]] = max(st.get("peak", {}).get(found["id"], 0), open_now)
        print(json.dumps({"task_id": found["id"], "run_id": run_id, "profile": profile, "claim_expires": clock + ttl, **st.get("claim_extra", {})}))
    elif verb == "heartbeat":
        found, positional = opts(rest)
        live = next((r for r in st["runs"] if r["id"] == int(found["--run-id"]) and r["task_id"] == positional[0] and r["ended_at"] is None), None)
        if live is None:
            die("cannot heartbeat: no live run")
        window = int(found.get("--ttl") or os.environ.get("HERMES_KANBAN_CLAIM_TTL_SECONDS", "900"))
        live["last_heartbeat_at"], live["claim_expires"] = clock, clock + window
        st.setdefault("heartbeats", []).append({"task": positional[0], "run_id": live["id"], "at": clock, "note": found.get("--note")})
    elif verb == "reclaim":
        found = task(rest[0])
        live = next((r for r in st["runs"] if found and r["task_id"] == found["id"] and r["ended_at"] is None), None)
        if found is None or found["status"] != "running" or live is None:
            die(f"cannot reclaim {rest[0]} (not running or unknown id)")
        live["ended_at"], live["status"], found["status"] = 2, "reclaimed", "ready"
        st.setdefault("failures", {})[found["id"]] = 0
        st.setdefault("events", []).append({"task_id": found["id"], "kind": "reclaimed", "run_id": live["id"], "created_at": 2, "payload": {"manual": True,
            "reason": rest[rest.index("--reason") + 1]}})
    elif verb == "schedule" and st.get("schedule_refuse"):
        die("schedule: this profile may not schedule cards on an external board")
    elif verb == "schedule":
        found = task(rest[0])
        if found is None or found["status"] not in ("todo", "ready", "running", "blocked"):
            die(f"cannot schedule {rest[0]} (unknown id or terminal state)")
        for live in [r for r in st["runs"] if r["task_id"] == found["id"] and r["ended_at"] is None]:
            live["ended_at"], live["status"] = clock, "scheduled"
        found["status"] = "scheduled"
        st.setdefault("events", []).append({"task_id": found["id"], "kind": "scheduled", "run_id": None, "created_at": clock, "payload": {"reason": " ".join(rest[1:])}})
    elif verb == "unblock":
        found = task(rest[0])
        if found is None or found["status"] not in ("blocked", "scheduled"):
            die(f"cannot unblock {rest[0]} (not blocked or scheduled)")
        st.setdefault("unblocked_from", []).append({"task": found["id"], "from": found["status"]})
        found["status"] = "ready"
        st.setdefault("events", []).append({"task_id": found["id"], "kind": "unblocked", "run_id": None, "created_at": clock, "payload": {}})
    elif verb == "block":
        found, positional = opts(rest)
        card = task(positional[0])
        if card is None or card["status"] not in ("running", "ready") or found.get("--kind") not in ("dependency", "needs_input", "capability", "transient"):
            die(f"cannot block {positional[0]}")
        card["status"] = "blocked"
        st.setdefault("events", []).append({"task_id": card["id"], "kind": "blocked", "run_id": None, "created_at": clock, "payload": {"kind": found["--kind"], "reason": " ".join(positional[1:])}})
    elif verb == "evidence" and rest[0] == "add":
        found, positional = opts(rest[1:])
        run_id = int(found["--run-id"])
        live = next((r for r in st["runs"] if r["id"] == run_id and r["task_id"] == positional[0] and r["ended_at"] is None), None)
        if live is None or st.get("evidence_refuse"):
            die("evidence refused: no live run" if live is None else "evidence refused: schema")
        accepted = {"merged_pr": ("pr_published", "pr_merged", "execution_ref"), "built_artifact": ("artifact_built", "execution_ref"),
                    "installed_app": ("app_installed", "artifact_built", "execution_ref"), "other": ("other_result", "execution_ref")}
        contract = json.loads(task(positional[0])["outcome_contract"])["kind"]
        if found["--kind"] not in accepted[contract]:
            die(f"evidence refused (mismatch): {found['--kind']} evidence does not belong to a {contract} contract; use one of {', '.join(accepted[contract])}")
        sent = json.loads(found["--json"])
        pull_url = str(sent.get("pr_url") or "")
        wanted = json.loads(task(positional[0])["outcome_contract"]).get("repo")
        if st.get("repo_strict") and pull_url and wanted and not pull_url.lower().startswith(f"https://github.com/{wanted}/pull/".lower()):
            die(f"evidence refused (mismatch): the pull request {pull_url} is not in {wanted}, the repository the contract requires")
        exact = {"artifact_built": ("name", "sha256"), "app_installed": ("app_id", "artifact_sha256", "host", "readback_sha256")}.get(found["--kind"])
        if exact is not None:
            absent, extra = [f for f in exact if f not in sent], sorted(set(sent) - set(exact))
            badhex = [f for f in exact if f.endswith("sha256") and f in sent and not re.fullmatch(r"[0-9a-f]{64}", str(sent[f]))]
            if absent or extra or badhex:
                die(f"evidence refused (malformed): {found['--kind']} takes exactly {', '.join(exact)}; missing {', '.join(absent) or 'none'}; "
                    f"unexpected {', '.join(extra) or 'none'}; not 64 lowercase hex {', '.join(badhex) or 'none'}")
        st["evidence"].append({"id": len(st["evidence"]) + 1, "task_id": positional[0], "run_id": run_id, "kind": found["--kind"], "payload": sent})
    elif verb == "evidence":
        print(json.dumps([e for e in st["evidence"] if e["task_id"] == rest[1]]))
    else:
        found, positional = opts(rest)
        if "--force" in found or "--metadata" not in found:
            die("complete takes no --force and needs --metadata", 2)
        card = task(positional[0])
        run_id = int(found["--run-id"])
        live = next((r for r in st["runs"] if r["id"] == run_id and card and r["task_id"] == card["id"] and r["ended_at"] is None), None)
        if card is None or live is None or card["status"] != "running":
            die("cannot complete: no live run")
        kinds = sorted(e["kind"] for e in st["evidence"] if e["task_id"] == card["id"] and e["run_id"] == run_id)
        if json.loads(card["outcome_contract"])["kind"] == "merged_pr" and not {"pr_published", "pr_merged"} <= set(kinds):
            die("cannot complete: the outcome contract needs verified pull request evidence")
        refuse = st.get("complete_refuse")
        published = json.loads(found["--metadata"]).get("published_pr", "")
        if not refuse or not (refuse.startswith("text-") or refuse == "bare"):
            st.setdefault("events", []).append({"task_id": card["id"], "kind": "pr_acceptance", "run_id": run_id, "created_at": 1,
                                                "payload": {"ok": not refuse, "classification": refuse or "success",
                                                            "detail": f"CI acceptance {refuse or 'success'} on the exact head", **st.get("receipt_extra", {})}})
        st.setdefault("completions", []).append({"task": card["id"], "run_id": run_id, "published": published, "kinds": kinds, "profile": profile})
        if refuse:
            die(f"cannot complete {card['id']}: PR acceptance {refuse[5:]}: no proof yet" if refuse.startswith("text-") else f"cannot complete {card['id']} (unknown id or terminal state)")
        card["status"], live["ended_at"] = "done", 2
        st.setdefault("failures", {})[card["id"]] = 0
    save()
'''

CHIEF = "ba-truong"
BOT = "meo-beo"
PROJECT = "shop"
REPO = "acme/shop"
DECISIONS = "none: bug fix, expected behaviour obvious from the report"
ALLOWED_VERBS = {"boards", "list", "show", "create", "link", "edit", "claim", "heartbeat", "reclaim", "evidence", "archive", "block", "schedule", "unblock"}
FORBIDDEN_TOKENS = {"dispatch", "daemon", "swarm", "specify", "decompose", "promote", "--force", "set-dispatch-mode", "switch", "rm"}
HEADER_KEYS = {"id", "project", "bot", "part", "decisions", "outcome", "stages", "reached", "state", "prs", "waits_on", "added", "updated", "reported"}


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Board:
    def __init__(self, run: Run) -> None:
        self.run = run
        self.path = run.hermes / "kanban-state.json"
        self.path.write_text(json.dumps({"dispatch_mode": "external", "tasks": [], "links": [], "evidence": [], "runs": [], "mutations": 0, "fail_at": None, "next": 1, "creates": [],
                                                "events": [], "completions": []}))

    def state(self) -> dict:
        return json.loads(self.path.read_text())

    def set(self, **changes: object) -> None:
        data = self.state()
        data.update(changes)
        self.path.write_text(json.dumps(data))

    def edit_card(self, key: str, **changes: object) -> None:
        data = self.state()
        for task in data["tasks"]:
            if f"Key: {key}" in task["body"].splitlines():
                task.update(changes)
        self.path.write_text(json.dumps(data))

    def add_evidence(self, key: str, kind: str, payload: dict, run_id: int = 1) -> None:
        data = self.state()
        card = next(t for t in data["tasks"] if f"Key: {key}" in t["body"].splitlines())
        data["evidence"].append({"id": len(data["evidence"]) + 1, "task_id": card["id"], "run_id": run_id, "kind": kind, "payload": payload})
        self.path.write_text(json.dumps(data))

    def stale_claim(self, key: str) -> None:
        data = self.state()
        card = next(t for t in data["tasks"] if f"Key: {key}" in t["body"].splitlines())
        live = next((r for r in data["runs"] if r["task_id"] == card["id"] and r["ended_at"] is None), None)
        if card["status"] != "running" or live is None:
            return
        live["ended_at"], live["status"], card["status"] = 2, "reclaimed", "ready"
        count = data.setdefault("failures", {}).get(card["id"], 0) + 1
        data["failures"][card["id"]] = count
        data["events"].append({"task_id": card["id"], "kind": "reclaimed", "run_id": live["id"], "created_at": 2, "payload": {"stale_lock": f"external:{card['assignee']}:{live['id']:032x}"}})
        if count >= 2:
            card["status"] = "blocked"
            data["events"].append({"task_id": card["id"], "kind": "gave_up", "run_id": live["id"], "created_at": 2, "payload": {}})
        self.path.write_text(json.dumps(data))

    def leave_claim(self, key: str, *kinds: str, url: str, head: str, commit: str) -> int:
        data = self.state()
        card = next(t for t in data["tasks"] if f"Key: {key}" in t["body"].splitlines())
        run_id = len(data["runs"]) + 1
        data["runs"].append({"id": run_id, "task_id": card["id"], "profile": card["assignee"], "started_at": 1, "ended_at": None})
        card["status"] = "running"
        payloads = {"pr_published": {"pr_url": url, "head_sha": head}, "pr_merged": {"pr_url": url, "head_sha": head, "merge_commit": commit}}
        for kind in kinds:
            data["evidence"].append({"id": len(data["evidence"]) + 1, "task_id": card["id"], "run_id": run_id, "kind": kind, "payload": payloads[kind]})
        self.path.write_text(json.dumps(data))
        return run_id

    def open_claims(self, key: str) -> list[int]:
        data = self.state()
        card = self.by_key()[key]
        return [r["id"] for r in data["runs"] if r["task_id"] == card["id"] and r["ended_at"] is None]

    def add_card(self, key: str, title: str, body: str, assignee: str = BOT, status: str = "ready") -> str:
        data = self.state()
        ident = f"t_{data['next']}"
        data["next"] += 1
        held = next((line.partition(": ")[2] for line in body.splitlines() if line.startswith("Outcome: ")), "merged-pr")
        kind = {"merged-pr": "merged_pr", "built": "built_artifact", "installed": "installed_app", "verified": "other"}.get(held, "merged_pr")
        data["tasks"].append({"id": ident, "title": title, "body": body, "assignee": assignee, "status": status, "created_by": assignee, "completion_contract": f"fleet-ci:{REPO}",
                              "outcome_contract": json.dumps({"kind": kind, "repo": REPO} if kind == "merged_pr" else {"kind": kind}), "result": None, "idempotency": key})
        self.path.write_text(json.dumps(data))
        return ident

    def legacy(self, key: str) -> None:
        data = self.state()
        for task in data["tasks"]:
            if f"Key: {key}" in task["body"].splitlines():
                task["body"] = "\n".join(lines(task)) + "\n\n"
        self.path.write_text(json.dumps(data))

    def body(self, key: str) -> str:
        return str(self.by_key()[key]["body"])

    def batch_starts(self) -> int:
        log = self.run.hermes / "hermes-batch-starts.log"
        return len(log.read_text().splitlines()) if log.exists() else 0

    def mutating(self) -> list[str]:
        return [verb[0] for verb in self.verbs() if verb[0] in ("create", "link", "edit", "claim", "reclaim", "evidence", "complete", "archive", "block", "schedule", "unblock")]

    def mutations(self) -> int:
        return int(self.state()["mutations"])

    def by_key(self) -> dict[str, dict]:
        return {line.partition(": ")[2]: t for t in self.state()["tasks"] for line in t["body"].splitlines() if line.startswith("Key: ")}

    def calls(self) -> list[tuple[str, list[str]]]:
        found = []
        log = self.run.hermes / "hermes-calls.log"
        for line in log.read_text().splitlines() if log.exists() else []:
            call = json.loads(line)
            if call[:1] == ["-p"]:
                profile, call = call[1], call[2:]
                if call[:1] == ["kanban"]:
                    found.append((profile, call[1:]))
        return found

    def verbs(self) -> list[tuple[str, ...]]:
        found = []
        for _, rest in self.calls():
            rest = rest[2:] if rest[:1] == ["--board"] else rest
            found.append(tuple(rest[:2]) if rest[0] in ("boards", "evidence") else (rest[0],))
        return found


FOOTER = "---- faker-kit machine fields (read by the kit, do not edit) ----"


def lines(task: dict) -> list[str]:
    rows = task["body"].splitlines()
    return rows[rows.index(FOOTER) + 1:] if FOOTER in rows else task["body"].partition("\n\n")[0].splitlines()


def readable(task: dict) -> str:
    rows = task["body"].splitlines()
    return "\n".join(rows[:rows.index(FOOTER)]).rstrip("\n") if FOOTER in rows else ""


def ledger(run: Run) -> None:
    def part(ident: int, project: str, state: str, text: str, **extra: object) -> dict:
        return {"id": ident, "project": project, "bot": BOT if project == PROJECT else "gone-bot", "part": text, "decisions": "owner said so", "outcome": "merged-pr", "stages": {},
                "state": state, "prs": [], "waits_on": None, "added": run.clock - 5000 + ident, "updated": run.clock - 4000 + ident, "reported": None, **extra}

    parts = [part(1, PROJECT, "handed-out", "Add search to the catalog"),
             part(2, PROJECT, "in-progress", "Build the release archive", outcome="built", stages={"built": "run-17"}, prs=[11]),
             part(3, PROJECT, "waiting", "Wire the export button", waits_on="shop#9"),
             part(4, PROJECT, "blocked", "Rework the checkout page", reported="blocked"),
             part(5, PROJECT, "ready-to-merge", "Ship the csv export", prs=[12], reported="ready-to-merge"),
             part(6, PROJECT, "merged", "Old merged part", prs=[3]),
             part(7, PROJECT, "abandoned", "Old abandoned part"),
             part(8, PROJECT, "taken-back", "Old taken back part"),
             part(9, "gone", "in-progress", "A part for a project that left")]
    folder = run.team / "loop"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{CHIEF}.json").write_text(json.dumps({"parts": parts, "digest_at": None}))
    units = run.team / "briefs" / BOT / "orchestrate" / PROJECT
    units.mkdir(parents=True, exist_ok=True)
    rows = ["csv-export\trunning\tdispatch/csv\t12\t" + "a" * 40 + "\thttps://claude.ai/code/session_csv\tcsv.md\tsonnet\tmedium\tchief\t\tclaude",
            "login-fix\tawaiting-answers\t\t\t\t\tlogin.md\tsonnet\tmedium\towner\t\tclaude",
            "old-merged\tmerged\tb\t3\t" + "b" * 40, "old-closed\tclosed", "Bad Row\trunning", "lonely"]
    (units / "units.tsv").write_text("\n".join(rows) + "\n")


def json_of(result: tuple[int, str, str]) -> dict:
    return json.loads(result[1]) if result[0] == 0 and result[1].strip() else {}


def kanban_scenario(run: Run, loop_store: type, loop_error: type[Exception]) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    board = Board(run)
    ledger(run)
    ledger_file = run.team / "loop" / f"{CHIEF}.json"
    marker = run.team / "kanban-cutover.json"
    ledger_hash = sha(ledger_file.read_text())

    def chief(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=CHIEF)

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    early = project("loop", "unit", "csv-export", "--title", "Visitors see the fixture change", "--part", "5")
    run.step("kanban: loop unit before the cutover is refused and creates nothing, since units still live in units.tsv",
             early[0] == 1 and "cutover is not done" in early[2] and board.mutations() == 0 and not board.state()["tasks"], early[2].strip())

    dry = chief("loop", "migrate", "--dry-run")
    shown = json_of(dry)
    run.step("kanban: the chief's migrate dry run counts open parts, skipped closed parts, and unmapped entries, makes no write call, and writes no marker",
             dry[0] == 0 and shown.get("mode") == "dry-run" and shown["board"] == {"slug": "default", "dispatch_mode": "external"} and shown["ledger_entries"] == 9 and shown["parts_open"] == 5
             and shown["parts_closed_skipped"] == {"merged": 1, "abandoned": 1, "taken-back": 1} and shown["cards_to_create"] == 5 and shown["cards_existing"] == 0 and shown["links_to_make"] == 0
             and [u["id"] for u in shown["unmapped"]] == ["9"] and "no longer on this machine" in shown["unmapped"][0]["reason"]
             and board.mutations() == 0 and not marker.exists() and set(board.verbs()) <= {("boards", "list"), ("list",)},
             json.dumps({k: shown.get(k) for k in ("parts_open", "cards_to_create", "unmapped")}))
    both = chief("loop", "migrate")
    neither = chief("loop", "migrate", "--dry-run", "--apply")
    run.step("kanban: migrate with neither flag runs --dry-run and says so, and with both flags still refuses",
             both[0] == 0 and "ran --dry-run, which changes nothing" in str(json_of(both).get("notice")) and board.mutations() == 0 and not marker.exists()
             and neither[0] == 1 and "exactly one" in neither[2], both[2].strip() or str(json_of(both).get("notice")))
    pdry = json_of(project("loop", "migrate", "--dry-run"))
    run.step("kanban: a project bot's dry run counts open and closed units, the unit that serves a part, and unmapped rows, and writes nothing",
             pdry.get("units_open") == 2 and pdry["units_closed"] == 2 and pdry["cards_to_create"] == 2 and pdry["links_to_make"] == 1
             and sorted(u["id"] for u in pdry["unmapped"]) == ["Bad Row", "lonely"] and board.mutations() == 0 and not marker.exists()
             and not board.state()["tasks"], json.dumps(pdry.get("unmapped")))

    board.set(dispatch_mode="workers")
    refused = chief("loop", "migrate", "--apply")
    run.step("kanban: apply on a board that spawns workers is refused, and nothing is created or marked",
             refused[0] == 1 and "not an external board" in refused[2] and board.mutations() == 0 and not board.state()["tasks"] and not marker.exists(), refused[2].strip())
    board.set(dispatch_mode="external")
    early_project = project("loop", "migrate", "--apply")
    run.step("kanban: a project bot cannot apply before the chief has, since units link to part cards",
             early_project[0] == 1 and "chief has not applied" in early_project[2] and board.mutations() == 0 and not board.state()["tasks"], early_project[2].strip())

    board.set(fail_at=3)
    broken = chief("loop", "migrate", "--apply")
    run.step("kanban: an interrupted apply leaves the cards it made, no marker, and a refusal that says nothing more was done",
             broken[0] == 1 and "did not accept" in broken[2] and len(board.state()["tasks"]) == 2 and not marker.exists(), broken[2].strip())
    applied = chief("loop", "migrate", "--apply")
    done = json_of(applied)
    cards = board.by_key()
    part_two = cards.get("faker-kit:chief:2", {})
    run.step("kanban: the rerun creates only the missing part cards, with no duplicates, and the marker appears only after the last card",
             applied[0] == 0 and done["cards_existing"] == 2 and len(done["cards_created"]) == 3 and sorted(cards) == [f"faker-kit:chief:{n}" for n in range(1, 6)]
             and len(board.state()["tasks"]) == 5
             and marker.exists() and all(c["marker_present"] is False for c in board.state()["creates"]) and oct(marker.stat().st_mode & 0o777) == "0o600", json.dumps(done["cards_created"]))
    one = cards["faker-kit:chief:1"]
    run.step("kanban: a migrated part card is created by and assigned to the chief, with its outcome and fleet-ci completion contract, a History line, and no decisions copied",
             one["created_by"] == CHIEF and one["assignee"] == CHIEF and one["title"] == "Add search to the catalog" and json.loads(one["outcome_contract"]) == {"kind": "merged_pr", "repo": REPO}
             and one["completion_contract"] == f"fleet-ci:{REPO}" and f"History: loop/{CHIEF}.json#1" in lines(one) and "State: handed-out" in lines(one)
             and not any(x.startswith("Decisions") for x in lines(one))
             and json.loads(part_two["outcome_contract"]) == {"kind": "built_artifact"} and 'Stage: built=run-17' in lines(part_two) and "PRs: 11" in lines(part_two)
             and "Waits-on: shop#9" in lines(cards["faker-kit:chief:3"]) and "Reported: ready-to-merge" in lines(cards["faker-kit:chief:5"]), json.dumps(lines(one)))
    before = (board.mutations(), marker.read_bytes())
    again = chief("loop", "migrate", "--apply")
    run.step("kanban: a second apply creates nothing, makes no link, and leaves the marker as it was",
             again[0] == 0 and json_of(again)["cards_created"] == [] and board.mutations() == before[0] and marker.read_bytes() == before[1], again[2].strip())

    board.set(fail_at=board.mutations() + 3)
    broken_units = project("loop", "migrate", "--apply")
    state = board.state()
    run.step("kanban: an interrupted project apply made the unit cards but not the link, and the marker lists no units yet",
             broken_units[0] == 1 and len(state["tasks"]) == 7 and state["links"] == [] and json.loads(marker.read_text())["units"] == {}, broken_units[2].strip())
    units_done = json_of(project("loop", "migrate", "--apply"))
    state = board.state()
    cards = board.by_key()
    csv, login = cards["faker-kit:shop:csv-export"], cards["faker-kit:shop:login-fix"]
    run.step("kanban: the project rerun creates no second unit card and makes the one link, with the unit as the prerequisite (link <unit> <part>)",
             units_done["cards_created"] == [] and units_done["links_made"] == 1 and state["links"] == [[csv["id"], cards["faker-kit:chief:5"]["id"]]]
             and len(state["tasks"]) == 7, json.dumps(state["links"]))
    run.step("kanban: a migrated unit card is created by and assigned to its project bot, with the part's outcome, History, PR and Session lines, and no row text beyond ids and links",
             csv["created_by"] == BOT and csv["assignee"] == BOT and csv["title"] == "csv-export" and csv["completion_contract"] == f"fleet-ci:{REPO}"
             and "Part: 5" in lines(csv) and "PR: 12" in lines(csv) and "Session: https://claude.ai/code/session_csv" in lines(csv)
             and f"History: briefs/{BOT}/orchestrate/{PROJECT}/units.tsv#csv-export" in lines(csv) and "Part:" not in " ".join(lines(login)) and "Session" not in " ".join(lines(login))
             and sorted(json.loads(marker.read_text())["units"][PROJECT]) == sorted([csv["id"], login["id"]]), json.dumps(lines(csv)))
    mutations = board.mutations()
    project("loop", "migrate", "--apply")
    run.step("kanban: a project bot's second apply makes no write call", board.mutations() == mutations, str(board.mutations()))

    run.clock += 60
    handed = chief("handoff", "--project", PROJECT, "--part", "Build the changelog archive", "--decisions", DECISIONS, "--outcome", "built",
                   "--title", "Releases ship a changelog archive")
    part = json_of(handed)
    new_card = board.by_key().get("faker-kit:chief:10", {})
    run.step("kanban: after the cutover a handoff creates the part card with the next id, over the ledger's and the cards' highest, and prints the usual keys plus the card",
             handed[0] == 0 and part.get("id") == 10 and set(part) >= HEADER_KEYS and part["card"] == new_card["id"] and new_card["assignee"] == CHIEF
             and json.loads(new_card["outcome_contract"]) == {"kind": "built_artifact"} and "Decisions: " + DECISIONS in lines(new_card)
             and "Outcome: built" in lines(new_card) and part["ref"] == "SHOP-1" and new_card["title"] == "SHOP-1 Releases ship a changelog archive"
             and "Ref: SHOP-1" in lines(new_card), json.dumps(part)[:200])
    dup = chief("handoff", "--project", PROJECT, "--part", "build the CHANGELOG archive", "--decisions", DECISIONS, "--title", "Releases ship a changelog archive")
    run.step("kanban: a part already open for the project is refused after the cutover too", dup[0] == 1 and "follow up with" in dup[2] and len(board.state()["tasks"]) == 8, dup[2].strip())

    shown_loop = json_of(chief("loop"))
    ids = [p["id"] for p in shown_loop["open"]]
    run.step("kanban: loop reads the cards with the ledger's output shape, the open parts, and what to tell the owner",
             ids == [1, 2, 3, 4, 5, 10] and all(set(p) >= HEADER_KEYS for p in shown_loop["open"]) and shown_loop["to_report"] == [] and shown_loop["open"][1]["stages"] == {"built": "run-17"}
             and shown_loop["open"][2]["waits_on"] == "shop#9", json.dumps(ids))
    run.clock += 60
    setting = json_of(chief("loop", "set", "10", "--state", "in-progress", "--pr", "31", "--pr", "30"))
    card_ten = board.by_key()["faker-kit:chief:10"]
    run.step("kanban: loop set rewrites the card's header: state, pull requests, and the updated time",
             setting.get("state") == "in-progress" and setting["prs"] == [30, 31] and "State: in-progress" in lines(card_ten) and "PRs: 30,31" in lines(card_ten)
             and f"Updated: {run.clock}" in lines(card_ten), json.dumps(lines(card_ten)))
    refuse_merge = chief("loop", "set", "10", "--state", "merged")
    bad_ref = chief("loop", "set", "10", "--evidence", 'built={"name": "release.tgz"}')
    run.step("kanban: a built part cannot be merged without built evidence, and malformed card evidence JSON is refused naming the one-line form; the card stays as it was",
             refuse_merge[0] == 1 and "built evidence" in refuse_merge[2] and bad_ref[0] == 1 and '--evidence built="<what was built> <its sha256' in bad_ref[2]
             and "State: in-progress" in lines(board.by_key()["faker-kit:chief:10"])
             and board.state()["evidence"] == [], refuse_merge[2].strip() + bad_ref[2].strip())
    board.set(evidence_refuse=True)
    payload = json.dumps({"name": "changelog.tgz", "sha256": "a" * 64})
    pal_refuses = chief("loop", "set", "10", "--state", "merged", "--evidence", f"built={payload}")
    run.step("kanban: when Kanban refuses the evidence the part is not changed and the refusal is surfaced",
             pal_refuses[0] == 1 and "did not accept the evidence" in pal_refuses[2] and "State: in-progress" in lines(board.by_key()["faker-kit:chief:10"]), pal_refuses[2].strip())
    board.set(evidence_refuse=False)
    merged = chief("loop", "set", "10", "--state", "merged", "--evidence", f"built={payload}")
    state = board.state()
    run.step("kanban: built evidence is recorded through a claim and evidence add, and the part is then merged in the same call",
             merged[0] == 0 and json_of(merged)["reached"] == "built" and [e["kind"] for e in state["evidence"]] == ["artifact_built"]
             and state["evidence"][0]["payload"] == {"name": "changelog.tgz", "sha256": "a" * 64}
             and "State: merged" in lines(board.by_key()["faker-kit:chief:10"]), merged[2].strip())
    run.clock += 60
    chief("loop", "set", "4", "--state", "abandoned")
    run.step("kanban: abandoning a part archives its card", next(t for t in board.state()["tasks"] if t["title"] == "Rework the checkout page")["status"] == "archived", "")
    run.clock += 60
    first = json_of(chief("loop", "digest"))
    second = json_of(chief("loop", "digest"))
    run.step("kanban: the digest reads the cards, names the closed parts once, and starts the next window",
             sorted(p["id"] for p in first["closed"]) == [4, 10] and second["closed"] == [] and sorted(p["id"] for p in first["in_flight"]) == [1, 2, 3, 5]
             and [p["id"] for p in first["waiting_on_owner"]] == [5],
             json.dumps([p["id"] for p in first["closed"]]))

    try:
        loop_store(run.team, CHIEF).add(PROJECT, BOT, "A late part", DECISIONS, run.clock)
        write_refused = ""
    except loop_error as err:
        write_refused = str(err)
    run.step("kanban: the old loop JSON is byte for byte what it was before the cutover, and a write to it is refused",
             sha(ledger_file.read_text()) == ledger_hash and "read-only history" in write_refused, write_refused)

    unit = json_of(project("loop", "unit", "parser-fix", "--title", "Visitors see the fixture change", "--part", "3", "--pr", "40"))
    cards = board.by_key()
    parser_card = cards["faker-kit:shop:parser-fix"]
    run.step("kanban: loop unit creates the unit card for the project bot, with the part's outcome, and links it as the part's prerequisite",
             unit.get("created") is True and unit["linked"] is True and parser_card["assignee"] == BOT and "Part: 3" in lines(parser_card) and "PRs: 40" in lines(parser_card)
             and [parser_card["id"], cards["faker-kit:chief:3"]["id"]] in board.state()["links"], json.dumps(unit))
    mutations = board.mutations()
    repeat = json_of(project("loop", "unit", "parser-fix", "--title", "Visitors see the fixture change", "--part", "3"))
    unknown_part = project("loop", "unit", "other-fix", "--title", "Visitors see the fixture change", "--part", "77")
    run.step("kanban: loop unit twice makes no second card and no second link, and a part that is not there is refused",
             repeat.get("created") is False and repeat["linked"] is False and board.mutations() == mutations and unknown_part[0] == 1 and "no part 77" in unknown_part[2], unknown_part[2].strip())
    listed = json_of(project("loop"))
    run.step("kanban: a project bot's loop lists its own unit cards", sorted(u["unit"] for u in listed["units"]) == ["csv-export", "login-fix", "parser-fix"], json.dumps(listed)[:200])
    wrong_role = [project("loop", "digest"), chief("loop", "unit", "x-1")]
    project_set = project("loop", "set", "1", "--state", "blocked")
    run.step("kanban: a project bot may not digest, the chief has no unit action, and a project bot's loop set takes only evidence on a unit card",
             all(r[0] == 1 and "not one of" in r[2] for r in wrong_role) and project_set[0] == 1
                 and "takes only --evidence" in project_set[2], " | ".join(r[2].strip() for r in (*wrong_role, project_set)))

    board.set(dispatch_mode="workers")
    mutations = board.mutations()
    blocked = [chief("handoff", "--project", PROJECT, "--part", "Another part", "--title", "Another part", "--decisions", DECISIONS), chief("loop", "set", "1", "--reported"),
               project("loop", "unit", "late-unit", "--title", "Visitors see the fixture change"), chief("loop", "migrate", "--apply")]
    reading = chief("loop")
    run.step("kanban: every write is refused while the board spawns workers, and reading still works",
             all(r[0] == 1 and "not an external board" in r[2] for r in blocked) and board.mutations() == mutations and reading[0] == 0, " | ".join(r[2].strip()[:60] for r in blocked))
    board.set(dispatch_mode="external")

    verbs = set(board.verbs())
    flat = {v[0] for v in verbs}
    tokens = {token for _, rest in board.calls() for token in rest}
    forbidden = {*FORBIDDEN_TOKENS, "complete"}
    run.step("kanban: the Kanban calls are only list, show, create, link, edit, claim, evidence and archive; no worker, dispatch, forced completion, or board change appears",
             flat <= ALLOWED_VERBS and not tokens & forbidden and ("boards", "create") not in verbs, ",".join(sorted(flat)))
    claims = [profile for profile, rest in board.calls() if "claim" in rest[:3]]
    run.step("kanban: a claim is made only by the card's own assignee, to record evidence", claims and set(claims) == {CHIEF}, json.dumps(claims))
    heir = json_of(project("loop", "unit", "parser-fix-2", "--title", "Visitors see the fixture again"))
    late = json_of(project("loop", "unit", "late-part", "--title", "Visitors see it late"))
    joined = json_of(project("loop", "unit", "late-part", "--part", "3"))
    parts = {row["unit"]: row["part"] for row in json_of(project("loop", "show"))["units"]}
    run.step("kanban: a replacement unit serves the part of the unit it replaces with no --part, and --part on a unit that has none is kept on its card",
             heir["part"] == 3 and heir["linked"] is True and late["part"] is None and joined["linked"] is True and (parts["parser-fix-2"], parts["late-part"]) == (3, 3), json.dumps(parts))


def head_of(n: int) -> str:
    return f"{n + 1000:040x}"


def commit_of(n: int) -> str:
    return f"{n:040x}"


def kanban_merge_scenario(run: Run, open_gates: Callable[[Run, int, str], None]) -> None:
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    board = Board(run)
    ledger(run)
    ledger_file = run.team / "loop" / f"{CHIEF}.json"
    tsv = run.team / "briefs" / BOT / "orchestrate" / PROJECT / "units.tsv"
    tsv.write_text(tsv.read_text() + "pay-fix\trunning\tb\t47\t" + "c" * 40 + "\n")
    marker = run.team / "kanban-cutover.json"

    def chief(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=CHIEF)

    def project(*argv: str) -> tuple[int, str, str]:
        return run.kit(*argv, bot=BOT)

    def add_pr(n: int, unit: str | None = None, **fields: object) -> None:
        body = f"Unit: {unit}\n\nChange for {unit}" if unit else "A change with no unit line"
        run.update_gh(lambda state: state["pulls"].append({**run.pull(n, head_of(n)), "body": body, **fields}))

    def settled(n: int, merged: bool, **fields: object) -> None:
        extra = {"state": "closed", "merged_at": "2026-10-10T00:00:00Z", "merge_commit_sha": commit_of(n)} if merged else {"state": "closed", "merged_at": None}
        add_pr(n, None, **extra, **fields)

    def merged_prs() -> list[int]:
        return [m["pr"] for m in run.merged()]

    def part(ident: int) -> dict:
        return next(p for p in json.loads(ledger_file.read_text())["parts"] if p["id"] == ident)

    def ready(n: int) -> None:
        open_gates(run, n, head_of(n))

    add_pr(10, "pre-unit")
    ready(10)
    pre = project("merge", "--pr", "10")
    run.step("kanban merge: before the cutover marker a merge makes no Kanban call at all and prints no card",
             pre[0] == 0 and merged_prs() == [10] and board.calls() == [] and "card" not in json_of(pre), pre[2].strip())

    for ident, prs in ((1, "41"), (3, "42"), (4, "43")):
        chief("loop", "set", str(ident), "--pr", prs)
    for text, pr in (("Build the nightly archive", "44"), ("Fix the cart total", "45"), ("Add dark mode", "46")):
        made = json_of(chief("handoff", "--project", PROJECT, "--part", text, "--title", text, "--decisions", DECISIONS, *(["--outcome", "built"] if "archive" in text else [])))
        chief("loop", "set", str(made["id"]), "--state", "in-progress", "--pr", pr)
    settled(41, True)
    settled(42, False)
    add_pr(43)
    add_pr(44, None, state="closed", merged_at="2026-10-10T00:00:00Z", merge_commit_sha=commit_of(44))
    add_pr(45, None, state="unknown")
    add_pr(46)
    settled(47, True)
    ledger_hash, tsv_hash = sha(ledger_file.read_text()), sha(tsv.read_text())

    dry = json_of(chief("loop", "migrate", "--dry-run"))
    pdry = json_of(project("loop", "migrate", "--dry-run"))
    section, psection = dry.get("reconcile", {}), pdry.get("reconcile", {})
    baseline = len(board.calls())
    run.step("kanban reconcile: the dry run reports what a reconcile would do from GitHub (merged, closed, unchanged, unreadable) and writes nothing",
             section.get("read") == 8 and section["would_set_merged"] == 1 and section["would_set_closed"] == 1 and section["unchanged"] == 2 and section["unreadable"] == 3
             and section["entries"]["merged"] == ["1"] and section["entries"]["closed"] == ["3"] and sorted(section["entries"]["unchanged"]) == ["12", "4"]
             and sorted(u["id"] for u in section["entries"]["unreadable"]) == ["11", "2", "5"] and psection["would_set_merged"] == 1 and psection["entries"]["merged"] == ["pay-fix"]
             and [u["id"] for u in psection["entries"]["unreadable"]] == ["csv-export"] and sha(ledger_file.read_text()) == ledger_hash and sha(tsv.read_text()) == tsv_hash
             and board.mutations() == 0 and not marker.exists(), json.dumps(section)[:300])

    first = json_of(chief("loop", "reconcile"))
    rows = {p["id"]: p for p in json_of(chief("loop", "show", "--all"))["open"]}
    run.step("kanban reconcile: a part whose pull request merged on GitHub with no message is set merged, a closed unmerged one abandoned, an open one left, and a built part awaits its evidence",
             first["set_merged"] == 1 and first["entries"]["merged"] == ["1"] and first["entries"]["closed"] == ["3"] and first["entries"]["unchanged"] == ["4", "12"]
             and first["entries"]["awaiting_stage_evidence"] == [{"id": "10", "outcome": "built"}] and rows[1]["state"] == "merged" and rows[3]["state"] == "abandoned"
             and rows[4]["state"] == "blocked" and rows[10]["state"] == "in-progress" and rows[10]["reached"] == "none", json.dumps(first["entries"])[:300])
    run.step("kanban reconcile: a GitHub read that fails or answers in a shape faker-kit does not trust changes nothing and is reported unreadable with its reason",
             sorted(u["id"] for u in first["entries"]["unreadable"]) == ["11", "2", "5"] and all(u["reason"] for u in first["entries"]["unreadable"])
             and rows[11]["state"] == "in-progress" and rows[5]["state"] == "ready-to-merge" and rows[2]["state"] == "in-progress"
             and any("usable state" in u["reason"] for u in first["entries"]["unreadable"] if u["id"] == "11"), json.dumps(first["entries"]["unreadable"])[:300])
    settled_hash = sha(ledger_file.read_text())
    again = json_of(chief("loop", "reconcile"))
    run.step("kanban reconcile: a second run changes nothing and says unchanged",
             again["set_merged"] == 0 and again["set_closed"] == 0 and again["entries"]["unchanged"] == ["4", "12"] and sha(ledger_file.read_text()) == settled_hash, json.dumps(again)[:200])

    run.update_gh(lambda state: next(p for p in state["pulls"] if p["number"] == 46).update(state="closed", merged_at="2026-10-11T00:00:00Z", merge_commit_sha=commit_of(46)))
    digest = json_of(chief("loop", "digest"))
    run.step("kanban reconcile: the digest reconciles first, so a part merged on GitHub with no message is in the digest as merged, and an unreadable read is named and leaves its part",
             digest["reconcile"]["set_merged"] == 1 and 12 in [p["id"] for p in digest["closed"]] and "11" in digest["reconcile"]["unreadable_ids"] and part(11)["state"] == "in-progress"
             and part(12)["state"] == "merged", json.dumps(digest["reconcile"]))

    reported = json_of(project("loop", "reconcile"))
    run.step("kanban reconcile: a project bot before the cutover only reports what it would set; units.tsv, the ledger, and Kanban are untouched",
             reported["mode"] == "report" and reported["set_merged"] == 0 and reported["would_set"]["merged"] == ["pay-fix"] and sha(tsv.read_text()) == tsv_hash
             and [u["id"] for u in reported["entries"]["unreadable"]] == ["csv-export"] and len(board.calls()) == baseline and board.mutations() == 0,
             json.dumps(reported)[:300])

    assert chief("loop", "migrate", "--apply")[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
    cards = board.by_key()
    run.step("kanban merge: the cutover is applied for the merge gate matrix (part cards for open parts, unit cards for the project's open units)",
             marker.exists() and "faker-kit:shop:csv-export" in cards and "faker-kit:shop:pay-fix" in cards and "faker-kit:chief:10" in cards
             and "faker-kit:chief:12" not in cards, ",".join(sorted(cards)))

    def card_key(unit: str) -> str:
        return f"faker-kit:{PROJECT}:{unit}"

    def case(label: str, n: int, unit: str | None, needle: str, create: bool = True, prepare: Callable[[], None] | None = None, undo: Callable[[], None] | None = None) -> None:
        add_pr(n, unit)
        if unit and create:
            assert project("loop", "unit", unit, "--title", "Visitors see the fixture change", "--pr", str(n))[0] == 0
        if prepare:
            prepare()
        ready(n)
        refused = project("merge", "--pr", str(n))
        not_merged = n not in merged_prs()
        base = len(board.calls())
        approved = project("merge", "--pr", str(n), "--owner-approved")
        run.step(f"kanban merge gate {label}: a labeled pull request with CI green on its exact head is refused, and --owner-approved merges it with no Kanban call",
                 refused[0] == 1 and needle in refused[2] and not_merged and approved[0] == 0 and n in merged_prs() and len(board.calls()) == base and "card" not in json_of(approved),
                 refused[2].strip())
        if undo:
            undo()

    case("(a) no unit card", 21, "ghost-a", "has no unit card for ghost-a", create=False)
    case("(a) no Unit line", 22, None, "no `Unit: <id>` first line")
    case("(b) card of another bot", 23, "other-b", "belongs to rival-bot, not meo-beo", prepare=lambda: board.edit_card(card_key("other-b"), assignee="rival-bot"))
    case("(c) card done", 24, "done-c", "already done", prepare=lambda: board.edit_card(card_key("done-c"), status="done"))
    case("(c) card archived", 25, "arch-c", "already archived", prepare=lambda: board.edit_card(card_key("arch-c"), status="archived"))
    case("(d) board unreadable", 26, "open-d", "could not read Kanban", prepare=lambda: board.set(boards_fail=True), undo=lambda: board.set(boards_fail=False))
    case("(e) board not external", 27, "open-e", "not an external board", prepare=lambda: board.set(dispatch_mode="workers"), undo=lambda: board.set(dispatch_mode="external"))
    case("(f) card bound to another pull request", 28, "bound-f", "bound to another pull request",
         prepare=lambda: board.add_evidence(card_key("bound-f"), "pr_published", {"pr_url": f"https://github.com/{REPO}/pull/99", "head_sha": "d" * 40}))

    add_pr(30, "ship-ok")
    assert project("loop", "unit", "ship-ok", "--title", "Visitors see the fixture change", "--pr", "30")[0] == 0
    ready(30)
    shipped = project("merge", "--pr", "30")
    ship = json_of(shipped)
    card = board.by_key()[card_key("ship-ok")]
    state = board.state()
    rows_for = [e for e in state["evidence"] if e["task_id"] == card["id"]]
    run.step("kanban merge: an open card owned by the caller lets the merge land and the card complete through Pal's rule: claim, pr_published, pr_merged with the merge commit, complete",
             shipped[0] == 0 and ship["card"] == {"id": card["id"], "completion": "done"} and card["status"] == "done" and [e["kind"] for e in rows_for] == ["pr_published", "pr_merged"]
             and rows_for[1]["payload"] == {"pr_url": f"https://github.com/{REPO}/pull/30", "head_sha": head_of(30), "merge_commit": commit_of(30)}
             and [c["published"] for c in state["completions"] if c["task"] == card["id"]] == [f"https://github.com/{REPO}/pull/30"]
             and [c["profile"] for c in state["completions"]] == [BOT], shipped[1].strip() or shipped[2].strip())

    add_pr(29, "legacy-u")
    assert project("loop", "unit", "legacy-u", "--title", "Visitors see the fixture change", "--pr", "29")[0] == 0
    board.legacy(card_key("legacy-u"))
    ready(29)
    legacy_ship = json_of(project("merge", "--pr", "29"))
    legacy_card = board.by_key()[card_key("legacy-u")]
    run.step("kanban merge: an old-layout card (fields on top, no footer) passes the card gate and completes through Pal's rule like a new one",
             legacy_ship["card"] == {"id": legacy_card["id"], "completion": "done"} and legacy_card["status"] == "done" and FOOTER not in legacy_card["body"], json.dumps(legacy_ship.get("card")))

    pal_cases = [("pending", "pending"), ("failure", "failure"), ("stale", "stale"), ("provenance", "provenance"), ("mismatch", "mismatch"), ("text-infra", "infra"), ("bare", "unknown")]
    for index, (mode, wanted) in enumerate(pal_cases):
        n, unit = 31 + index, f"pal-{mode}"
        add_pr(n, unit)
        assert project("loop", "unit", unit, "--title", "Visitors see the fixture change", "--pr", str(n))[0] == 0
        ready(n)
        board.set(complete_refuse=mode)
        result = project("merge", "--pr", str(n))
        out = json_of(result)
        card = board.by_key()[card_key(unit)]
        state = board.state()
        run.step(f"kanban merge: Pal refusing completion ({wanted}) leaves the pull request merged, the card State merged, and completion pending, reported once with its classification",
                 result[0] == 0 and out["merged"] is True and n in merged_prs() and out["card"]["completion"] == "pending" and out["card"]["classification"] == wanted
                 and "State: merged" in lines(card) and f"PRs: {n}" in lines(card)
                 and out["card"]["id"] == card["id"] and out["card"]["detail"] and card["status"] == "scheduled" and board.open_claims(card_key(unit)) == []
                 and f"Status: merged, waiting for Kanban acceptance: {wanted}" in card["body"]
                 and len([c for c in state["completions"] if c["task"] == card["id"]]) == 1 and len([r for r in state["runs"] if r["task_id"] == card["id"]]) == 1,
                 json.dumps(out.get("card")))
    board.set(complete_refuse=None)

    job = "https://github.com/TitoniumLab/SmileWallpaper/actions/runs/44002827263/job/133770839492"
    head = "4f8722139d321a5acca2c5ecd22677535493431e"
    real = {"head_sha": head, "pr_url": "https://github.com/TitoniumLab/SmileWallpaper/pull/1", "detail": "", "policy": "fleet-ci",
            "checks": [{"name": "build", "id": 133770839492, "url": job, "head_sha": head, "classification": "failure", "conclusion": "failure", "qualifying": False,
                        "workflow": ".github/workflows/ci.yml"}]}
    hostile = {"head_sha": "nothex", "pr_url": "https://evil.example/pull/9", "detail": "",
               "checks": [{"name": 7, "url": job, "classification": "failure"},
                          {"name": "lint", "url": "https://evil.example/x", "classification": "failure"},
                          {"name": "x" * 500, "url": job, "classification": "failure"},
                          {"name": "ghp_abcdefghijklmnopqrstuvwxyz0123456789", "workflow": "w.yml", "url": job, "classification": "failure"},
                          {"name": "ok-check", "workflow": "ci.yml", "url": job, "classification": "success"},
                          {"name": "unit", "workflow": "ci.yml", "url": job, "classification": "failure"}]}
    replays = [("failure", real), ("infra", {"checks": [], "detail": "GitHub acceptance evidence unavailable or incomplete; check gh authentication/API access and retry."}),
               ("pending", {}), ("missing", {}), ("failure", hostile), ("bare", {})]
    seen: dict[str, dict] = {}
    for index, (mode, extra) in enumerate(replays):
        n, unit = 80 + index, f"replay-{index}"
        add_pr(n, unit)
        assert project("loop", "unit", unit, "--title", "Visitors see the fixture change", "--pr", str(n))[0] == 0
        ready(n)
        board.set(complete_refuse=mode, receipt_extra=extra)
        seen[unit] = json_of(project("merge", "--pr", str(n)))["card"]
    board.set(complete_refuse=None, receipt_extra={})
    real_card, infra_card, pending_card, missing_card, hostile_card, bare_card = (seen[f"replay-{i}"] for i in range(6))
    run.step("kanban refusal detail: a failed CI receipt names the check, workflow, job link, head, and pull request, with the checks as separate fields",
             real_card["classification"] == "failure"
             and real_card["detail"] == f"head 4f8722139d32, pull request #1: CI failure on build (.github/workflows/ci.yml): {job}"
             and real_card["checks"] == [{"name": "build", "workflow": ".github/workflows/ci.yml", "classification": "failure", "url": job}], json.dumps(real_card))
    run.step("kanban refusal detail: infra, pending, and missing receipts keep their own detail",
             infra_card["detail"].startswith("GitHub acceptance evidence unavailable") and "checks" not in infra_card
             and pending_card["detail"] == "CI acceptance pending on the exact head" and missing_card["detail"] == "CI acceptance missing on the exact head",
             json.dumps([infra_card, pending_card, missing_card]))
    shown = json.dumps(hostile_card)
    run.step("kanban refusal detail: malformed or hostile check entries are dropped or scrubbed and never printed raw",
             [c["name"] for c in hostile_card["checks"]] == ["[removed]", "unit"] and "ghp_" not in shown and "evil.example" not in shown and "xxxx" not in shown
             and "nothex" not in shown and "pull request #" not in hostile_card["detail"], shown)
    run.step("kanban refusal detail: a Kanban refusal with no receipt for the run keeps its text and says so",
             "unknown id or terminal state" in bare_card["detail"] and bare_card["detail"].endswith(" (receipt: none for this run)") and "checks" not in bare_card, json.dumps(bare_card))
    add_pr(60, "wait-u")
    add_pr(61, "wait-v")
    assert project("loop", "unit", "wait-u", "--title", "Visitors see the fixture change", "--pr", "60")[0] == 0
    assert project("loop", "unit", "wait-v", "--title", "Visitors see the fixture change", "--pr", "61")[0] == 0
    def hold(n: int) -> None:
        run.update_gh(lambda state: state["check_runs"].__setitem__(head_of(n), [{"name": "check", "status": "in_progress", "conclusion": ""}]))

    for n, unit, change, needle in ((60, "wait-u", {"assignee": "rival-bot"}, "belongs to rival-bot"), (61, "wait-v", {"status": "done"}, "already done")):
        ready(n)
        hold(n)
        run.sleeps.clear()
        run.on_sleep = [lambda unit=unit, change=change: board.edit_card(card_key(unit), **change)]
        waiting = project("merge", "--pr", str(n), "--wait", "300")
        run.on_sleep = []
        run.step(f"kanban merge: a card changed while --wait polls ({needle}) refuses on the next poll and merges nothing",
                 waiting[0] == 1 and needle in waiting[2] and n not in merged_prs() and run.sleeps == [30.0], f"{waiting[2].strip()} {run.sleeps}")

    add_pr(62, "ci-u")
    assert project("loop", "unit", "ci-u", "--title", "Visitors see the fixture change", "--pr", "62")[0] == 0
    ready(62)
    run.update_gh(lambda state: state["check_runs"].__setitem__(head_of(62), [{"name": "check", "status": "completed", "conclusion": "failure"}]))
    red = project("merge", "--pr", "62")
    add_pr(63, "cord-u")
    assert project("loop", "unit", "cord-u", "--title", "Visitors see the fixture change", "--pr", "63")[0] == 0
    ready(63)
    raised = project("andon", "raise", "card", "gate", "probe")
    cord = project("merge", "--pr", "63")
    project("andon", "clear")
    run.step("kanban merge: after the cutover a failed CI check and a pulled andon cord refuse an owned card's pull request exactly as before",
             red[0] == 1 and "checks have not all passed" in red[2] and cord[0] == 1 and "andon" in cord[2].lower() and raised[0] == 0 and 62 not in merged_prs() and 63 not in merged_prs(),
             red[2].strip() + cord[2].strip())

    add_pr(51)
    run.update_gh(lambda state: next(p for p in state["pulls"] if p["number"] == 51).update(state="closed", merged_at=None, body="Unit: dead-u"))
    assert project("loop", "unit", "dead-u", "--title", "Visitors see the fixture change", "--pr", "51")[0] == 0

    board.set(complete_refuse="pending")
    stuck = json_of(project("loop", "reconcile"))
    state = board.state()
    pal_units = [f"pal-{mode}" for mode, _ in pal_cases]
    refused_ids = {r["id"]: r for r in stuck["entries"]["completion_pending"]}
    runs_per = {u: len([r for r in state["runs"] if r["task_id"] == board.by_key()[card_key(u)]["id"]]) for u in pal_units}
    evidence_per = {u: len([e for e in state["evidence"] if e["task_id"] == board.by_key()[card_key(u)]["id"]]) for u in pal_units}
    dead = board.by_key()[card_key("dead-u")]
    run.step("kanban reconcile: after the cutover a merged pull request completes its unit card only on Pal accepting; a "
             "refusal schedules the card, with no claim left open, and never leaves it ready",
             {u: refused_ids[u]["classification"] for u in pal_units} == {f"pal-{mode}": wanted for mode, wanted in pal_cases}
             and all(v == 1 for v in runs_per.values()) and all(v == 2 for v in evidence_per.values())
             and all(refused_ids[u].get("held") is True and refused_ids[u]["retry_after"] > run.clock for u in pal_units)
             and all(board.by_key()[card_key(u)]["status"] == "scheduled" and board.open_claims(card_key(u)) == [] for u in pal_units)
             and all(len([c for c in state["completions"] if c["task"] == board.by_key()[card_key(u)]["id"]]) == 1 for u in pal_units),
             json.dumps(stuck["entries"]["completion_pending"])[:300])
    run.step("kanban reconcile: a closed unmerged pull request abandons its unit card and archives it, and a GitHub read error on another unit changes nothing",
             "dead-u" in stuck["entries"]["closed"] and dead["status"] == "archived" and "State: abandoned" in lines(dead) and "csv-export" in [u["id"] for u in stuck["entries"]["unreadable"]]
             and "State: in-progress" in lines(board.by_key()[card_key("csv-export")]), json.dumps(stuck["entries"]["closed"]))
    board.set(complete_refuse=None)
    run.clock += 1000
    done = json_of(project("loop", "reconcile"))
    state = board.state()
    run.step("kanban reconcile: once Pal accepts, the open units complete on one fresh claim with evidence of their own run, and their header says merged",
             all(u in done["entries"]["merged"] for u in pal_units)
             and all(board.by_key()[card_key(u)]["status"] == "done" and "State: merged" in lines(board.by_key()[card_key(u)]) for u in pal_units)
             and all(len([e for e in state["evidence"] if e["task_id"] == board.by_key()[card_key(u)]["id"]]) == 4 for u in pal_units)
             and all(len([r for r in state["runs"] if r["task_id"] == board.by_key()[card_key(u)]["id"]]) == 2
             and board.open_claims(card_key(u)) == [] for u in pal_units), json.dumps(done["entries"]["merged"]))
    mutations = board.mutations()
    quiet = json_of(project("loop", "reconcile"))
    run.step("kanban reconcile: a second run after completion changes nothing", quiet["set_merged"] == 0 and quiet["set_closed"] == 0 and board.mutations() == mutations, json.dumps(quiet)[:200])
    add_pr(90, "repeat-u")
    assert project("loop", "unit", "repeat-u", "--title", "Visitors see the fixture change", "--pr", "90")[0] == 0
    ready(90)
    board.set(complete_refuse="failure", receipt_extra=real)
    assert project("merge", "--pr", "90")[0] == 0
    first = json_of(project("loop", "reconcile"))
    m1 = board.mutations()
    second = json_of(project("loop", "reconcile"))
    m2 = board.mutations()
    third = json_of(project("loop", "reconcile"))
    m3 = board.mutations()
    board.set(complete_refuse=None, receipt_extra={})

    def lines_of(out: dict) -> list[str]:
        return sorted(r["detail"] for r in out["entries"]["completion_pending"] if "build" in r["detail"])

    run.step("kanban refusal detail: loop reconcile prints the same named line on a repeat pass, and the repeats make no Kanban write",
             lines_of(first) and lines_of(first) == lines_of(second) == lines_of(third) and all(r.get("checks") for r in third["entries"]["completion_pending"] if "build" in r["detail"])
             and m3 == m2 == m1, json.dumps(third["entries"]["completion_pending"])[:300])
    assert project("loop", "reconcile")[0] == 0


    events_scenario(run, board, project, add_pr, card_key)

    for text, pr, merged in (("Add the wishlist", 48, True), ("Add reviews", 49, True), ("Add gift cards", 50, False)):
        made = json_of(chief("handoff", "--project", PROJECT, "--part", text, "--title", text, "--decisions", DECISIONS))
        assert chief("loop", "set", str(made["id"]), "--state", "in-progress", "--pr", str(pr))[0] == 0
        settled(pr, merged)
    assert project("loop", "unit", "u14", "--title", "Visitors see the fixture change", "--part", "14")[0] == 0
    board.set(complete_refuse="pending")
    stuck = json_of(chief("loop", "reconcile"))
    cards = board.by_key()
    unit_card = cards[card_key("u14")]
    run.step("kanban reconcile: the chief completes a part only through Pal, waits for the part's unit cards, leaves a built part awaiting its evidence, and abandons a closed part",
             {r["id"]: r["classification"] for r in stuck["entries"]["completion_pending"]} == {"13": "pending"}
             and stuck["entries"]["waiting_on_units"] == [{"id": "14", "card": cards["faker-kit:chief:14"]["id"], "units": [unit_card["id"]]}]
             and stuck["entries"]["awaiting_stage_evidence"] == [{"id": "10", "outcome": "built"}] and stuck["entries"]["closed"] == ["15"] and cards["faker-kit:chief:15"]["status"] == "archived"
             and cards["faker-kit:chief:13"]["status"] == "scheduled" and cards["faker-kit:chief:14"]["status"] != "done" and cards["faker-kit:chief:10"]["status"] != "done",
             json.dumps(stuck["entries"])[:300])
    board.set(complete_refuse=None)
    run.clock += 1000
    finished = json_of(chief("loop", "reconcile"))
    cards = board.by_key()
    part_rows = {p["id"]: p for p in json_of(chief("loop", "show", "--all"))["open"]}
    kinds = [e["kind"] for e in board.state()["evidence"] if e["task_id"] == cards["faker-kit:chief:13"]["id"]
        and e["run_id"] == max(r["id"] for r in board.state()["runs"] if r["task_id"] == cards["faker-kit:chief:13"]["id"])]
    mutations = board.mutations()
    final = json_of(chief("loop", "reconcile"))
    run.step("kanban reconcile: with an accepted receipt the chief's part card completes with its pull request evidence, shows merged, and a further run changes nothing",
             finished["entries"]["merged"] == ["13"] and cards["faker-kit:chief:13"]["status"] == "done" and kinds == ["pr_published", "pr_merged"] and part_rows[13]["state"] == "merged"
             and final["set_merged"] == 0 and board.mutations() == mutations, json.dumps(finished["entries"]["merged"]))

    stage_deadlock_scenario(run, board, chief, project, add_pr, card_key)

    calls = board.calls()
    flat = {v[0] for v in set(board.verbs())}
    tokens = {token for _, rest in calls for token in rest}
    completes = [rest for _, rest in calls if "complete" in rest[:3]]
    run.step("kanban merge and reconcile: Kanban calls are only the allowed verbs and complete, each complete names its run, and no forced completion, dispatch, worker, or board change appears",
             flat <= ALLOWED_VERBS | {"complete"} and not tokens & FORBIDDEN_TOKENS and completes and all("--run-id" in c and "--metadata" in c for c in completes), ",".join(sorted(flat)))


def stage_deadlock_scenario(run: Run, board: Board, chief: Callable[..., tuple[int, str, str]], project: Callable[..., tuple[int, str, str]],
                            add_pr: Callable[..., None], card_key: Callable[[str], str]) -> None:
    def url(n: int) -> str:
        return f"https://github.com/{REPO}/pull/{n}"

    run.clock += 60
    made = json_of(chief("handoff", "--project", PROJECT, "--part", "Install the sale debug build", "--title", "Sale debug builds install on a device", "--decisions", DECISIONS,
                        "--outcome", "installed"))
    pid, part_key = str(made["id"]), f"faker-kit:chief:{made['id']}"
    add_pr(70, "sale-debug")
    assert chief("loop", "set", pid, "--state", "in-progress", "--pr", "70")[0] == 0
    assert project("loop", "unit", "sale-debug", "--title", "Visitors see the sale fixture change", "--part", pid, "--pr", "70")[0] == 0
    part_card, unit_card = board.by_key()[part_key], board.by_key()[card_key("sale-debug")]

    def kanban_cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(run.bin / "hermes"), "-p", BOT, "kanban", "--board", "default", *args], capture_output=True, text=True, env=run.env(), check=False)

    shown = json.loads(kanban_cli("show", part_card["id"], "--json").stdout)
    refused_claim = kanban_cli("claim", part_card["id"], "--json")
    merged_at = {"state": "closed", "merged_at": "2026-10-10T00:00:00Z", "merge_commit_sha": commit_of(70)}
    run.update_gh(lambda state: next(p for p in state["pulls"] if p["number"] == 70).update(merged_at))
    stuck_part = json_of(chief("loop", "reconcile"))
    stuck_unit = json_of(project("loop", "reconcile"))
    run.step("stage evidence: the fixture is a part (installed) with its unit card open, so Kanban shows the part card todo, refuses to claim it, and reconcile holds both for stage evidence",
             shown["task"]["status"] == "todo" and shown["parents"] == [unit_card["id"]] and refused_claim.returncode != 0
             and f"cannot claim {part_card['id']}: status=todo; another claimant holds it or it is not ready" in refused_claim.stderr
             and {"id": pid, "outcome": "installed"} in stuck_part["entries"]["awaiting_stage_evidence"]
             and {"id": "sale-debug", "outcome": "installed"} in stuck_unit["entries"]["awaiting_stage_evidence"] and board.open_claims(part_key) == [],
             refused_claim.stderr.strip() + json.dumps(stuck_part["entries"]["awaiting_stage_evidence"]))

    runs_before, evidence_before = len(board.state()["runs"]), len(board.state()["evidence"])
    bad = chief("loop", "set", pid, "--evidence", 'installed={"name": "sale.apk"}')
    run.step("stage evidence: a malformed value is refused with the usual one-line form while the unit is open, and nothing changes",
             bad[0] == 1 and '--evidence installed="app_id=<app-id> host=<host>' in bad[2] and not any(line.startswith("Stage: ") for line in lines(board.by_key()[part_key]))
             and len(board.state()["runs"]) == runs_before, bad[2].strip())

    note = "app_id=com.sale.debug host=emulator-5554 artifact_sha256=" + "c" * 64 + " readback_sha256=" + "c" * 64
    saved = chief("loop", "set", pid, "--evidence", f"installed={note}")
    saved_out = json_of(saved)
    state = board.state()
    run.step("stage evidence: with the unit card open the stage is saved in the part's header, no claim is taken, no Kanban evidence row is written, and the output says so",
             saved[0] == 0 and any(line.startswith("Stage: installed=") for line in lines(board.by_key()[part_key])) and saved_out["stages"].get("installed")
             and "completion adds the evidence to Kanban" in saved_out["evidence_note"] and len(state["runs"]) == runs_before and len(state["evidence"]) == evidence_before
             and board.open_claims(part_key) == [], saved[2].strip() or saved[1][:300])

    after_stage = json_of(chief("loop", "reconcile"))
    run.step("stage evidence: loop reconcile no longer reports the part as awaiting stage evidence and the part waits for its open unit card; nothing is completed yet",
             pid not in [a["id"] for a in after_stage["entries"]["awaiting_stage_evidence"]]
             and {"id": pid, "card": part_card["id"], "units": [unit_card["id"]]} in after_stage["entries"]["waiting_on_units"]
             and board.by_key()[part_key]["status"] == "ready" and board.by_key()[card_key("sale-debug")]["status"] == "scheduled", json.dumps(after_stage["entries"])[:300])

    unit_done = json_of(project("loop", "reconcile"))
    unit_after = board.by_key()[card_key("sale-debug")]
    unit_kinds = sorted(e["kind"] for e in board.state()["evidence"] if e["task_id"] == unit_after["id"])
    run.step("stage evidence: the unit's merged pull request completes the unit card through reconcile, with only the part's stage "
             "row on the completing run, never a pr_published row the installed contract refuses",
             "sale-debug" in unit_done["entries"]["merged"] and unit_done["entries"]["awaiting_stage_evidence"] == [] and unit_after["status"] == "done"
             and unit_kinds == ["app_installed"], json.dumps(unit_done["entries"])[:300])

    part_done = json_of(chief("loop", "reconcile"))
    final_part = board.by_key()[part_key]
    part_run = max(r["id"] for r in board.state()["runs"] if r["task_id"] == final_part["id"])
    part_rows = sorted(e["kind"] for e in board.state()["evidence"] if e["task_id"] == final_part["id"] and e["run_id"] == part_run)
    completions = [c for c in board.state()["completions"] if c["task"] in (final_part["id"], unit_after["id"])]
    run.step("stage evidence: the part then completes through reconcile only, with its stage row on the completing run, Pal's acceptance deciding, and each card completed once",
             pid in part_done["entries"]["merged"] and final_part["status"] == "done" and "State: merged" in lines(final_part) and part_rows == ["app_installed"]
             and [c["task"] for c in completions] == [unit_after["id"], final_part["id"]] and all(c["published"] == url(70) for c in completions) and board.open_claims(part_key) == [],
             json.dumps({"unit": [unit_after["status"], unit_kinds], "part": [final_part["status"], part_rows]}))

    claimable = json_of(chief("handoff", "--project", PROJECT, "--part", "Build the sale archive", "--title", "Sale archives build for release", "--decisions", DECISIONS, "--outcome", "built"))
    kept_runs = len(board.state()["runs"])
    row = chief("loop", "set", str(claimable["id"]), "--evidence", 'built=Built sale-archive.tgz sha256 ' + "c" * 64)
    row_out = json_of(row)
    row_state = board.state()
    row_card = board.by_key()[f"faker-kit:chief:{claimable['id']}"]
    run.step("stage evidence: a part that Kanban lets us claim still writes its row on a claim that is released at once, and its output has no deferral note",
             row[0] == 0 and "evidence_note" not in row_out and [e["kind"] for e in row_state["evidence"] if e["task_id"] == row_card["id"]] == ["artifact_built"]
             and len(row_state["runs"]) == kept_runs + 1 and board.open_claims(f"faker-kit:chief:{claimable['id']}") == [], row[2].strip() or row[1][:200])

    for n, unit in ((71, "bump-lint"),):
        add_pr(n, unit)
        assert project("loop", "unit", unit, "--title", "Visitors see the fixture change", "--pr", str(n))[0] == 0
        board.leave_claim(card_key(unit), url=url(n), head=head_of(n), commit=commit_of(n))
        run.update_gh(lambda state, n=n: next(p for p in state["pulls"] if p["number"] == n).update({"state": "closed", "merged_at": "2026-10-10T00:00:00Z", "merge_commit_sha": commit_of(n)}))
    before = board.by_key()[card_key("bump-lint")]
    live_before = board.open_claims(card_key("bump-lint"))
    folded = project("loop", "close", "bump-lint", "--as", "folded", "--reason", "merged, but its check run never finishes; the change shipped")
    after = board.by_key()[card_key("bump-lint")]
    state = board.state()
    run.step("folded close: loop close of a unit whose pull request merged, in any kind, settles the card as merged and answers that it is already merged and must not be relaunched: the live "
             "claim is released, the card is done and never archived as abandoned",
             before["status"] == "running" and live_before and folded[0] == 0 and json_of(folded)["closed"] is False and json_of(folded)["settled"] is True
             and json_of(folded)["answer"] == "bump-lint is already merged as #71; the card is settled, do not relaunch it" and after["status"] == "done"
             and board.open_claims(card_key("bump-lint")) == [] and "State: abandoned" not in lines(after) and "State: merged" in lines(after)
             and any(c["task"] == after["id"] for c in state["completions"]), folded[1][:300] or folded[2].strip())
    again = json_of(project("loop", "reconcile"))
    run.step("folded close: a later reconcile leaves the settled card alone",
             after["id"] not in json.dumps(again["entries"]) and board.by_key()[card_key("bump-lint")]["status"] == "done", json.dumps(again["entries"])[:200])


def events_scenario(run: Run, board: Board, project: Callable[..., tuple[int, str, str]], add_pr: Callable[..., None], card_key: Callable[[str], str]) -> None:
    def url(n: int) -> str:
        return f"https://github.com/{REPO}/pull/{n}"

    merged_at = {"state": "closed", "merged_at": "2026-10-10T00:00:00Z"}
    plan = {147: ("open-run", True), 148: ("no-run", True), 149: ("stale-run", True), 150: ("open-run", True), 151: ("no-run", True), 152: ("stale-run", True),
            154: ("open-run", True), 153: ("open-run", False)}
    for n, (shape, merged) in plan.items():
        unit = f"event-{n}"
        add_pr(n, unit)
        assert project("loop", "unit", unit, "--title", "Visitors see the fixture change", "--pr", str(n))[0] == 0
        key = card_key(unit)
        if shape != "no-run":
            board.leave_claim(key, url=url(n), head=head_of(n), commit=commit_of(n))
        if shape == "stale-run":
            board.stale_claim(key)
            board.leave_claim(key, url=url(n), head=head_of(n), commit=commit_of(n))
        extra = {**merged_at, "merge_commit_sha": commit_of(n)} if merged else {"state": "closed", "merged_at": None}
        run.update_gh(lambda state, n=n, extra=extra: next(p for p in state["pulls"] if p["number"] == n).update(extra))
    done = json_of(project("loop", "reconcile"))
    cards = {n: board.by_key()[card_key(f"event-{n}")] for n in plan}
    run.step("card events: Pal replay, one reconcile ends merged #147-#152 and #154 (open run, none, stale reclaimed first) done and unmerged #153 archived and abandoned, no claim left",
             all(cards[n]["status"] == "done" for n, (_, merged) in plan.items() if merged) and cards[153]["status"] == "archived" and "State: abandoned" in lines(cards[153])
             and all(board.open_claims(card_key(f"event-{n}")) == [] for n in plan) and "event-153" in done["entries"]["closed"], json.dumps(done["entries"])[:300])

    for n, label in ((155, "ready"), (156, "draft")):
        add_pr(n, f"event-{n}", **({"draft": True} if label == "draft" else {}))
        assert project("loop", "unit", f"event-{n}", "--title", "Visitors see the fixture change", "--pr", str(n))[0] == 0
        board.leave_claim(card_key(f"event-{n}"), url=url(n), head=head_of(n), commit=commit_of(n))

    def published(n: int) -> list[str]:
        card = board.by_key()[card_key(f"event-{n}")]
        return [e["payload"]["head_sha"] for e in board.state()["evidence"] if e["task_id"] == card["id"] and e["kind"] == "pr_published"]

    first = json_of(project("loop", "reconcile"))
    run.step("card events: an open ready pull request records pr_published once on the live run, and a draft records nothing",
             published(155) == [head_of(155)] and published(156) == [] and "event-155" in first["entries"]["published"], json.dumps(first["entries"]["published"]))
    before = board.mutations()
    project("loop", "reconcile")
    run.step("card events: the same head again writes nothing", board.mutations() == before and published(155) == [head_of(155)], str(board.mutations()))
    new_head = f"{2155:040x}"
    run.update_gh(lambda state: next(p for p in state["pulls"] if p["number"] == 155).update(head=new_head))
    project("loop", "reconcile")
    after = board.mutations()
    project("loop", "reconcile")
    run.step("card events: a new head adds its evidence to the current run once and a repeat writes nothing", published(155) == [head_of(155), new_head] and board.mutations() == after,
             json.dumps(published(155)))

    add_pr(157, "event-157")
    assert project("loop", "unit", "event-157", "--title", "Visitors see the fixture change", "--pr", "157")[0] == 0
    board.leave_claim(card_key("event-157"), url=url(157), head=head_of(157), commit=commit_of(157))
    run.update_gh(lambda state: next(p for p in state["pulls"] if p["number"] == 157).update(**merged_at, merge_commit_sha=commit_of(157)))
    board.set(complete_refuse="pending")
    refused = json_of(project("loop", "reconcile"))
    card = board.by_key()[card_key("event-157")]
    row = next((r for r in refused["entries"]["completion_pending"] if r["card"] == card["id"]), {})
    run.step("card events: a Pal refusal schedules the card, claim released, names the head, never forced",
             card["status"] == "scheduled" and board.open_claims(card_key("event-157")) == [] and row.get("head") == head_of(157) and row.get("classification") == "pending", json.dumps(row))
    board.set(complete_refuse=None)
    run.clock += 1000
    project("loop", "reconcile")
    run.step("card events: once the hold has passed the next reconcile retries and completes the card", board.by_key()[card_key("event-157")]["status"] == "done", "")

    add_pr(158, "event-ghost")
    before = board.state()["creates"]
    project("loop", "reconcile")
    check = project("loop", "check")
    checked = json.loads(check[1])
    run.step("card events: a pull request with no unit card gets none from reconcile; loop check lists it with the fix",
             check[0] == 4 and board.state()["creates"] == before and card_key("event-ghost") not in board.by_key()
             and any("event-ghost" in line and "faker-kit loop unit event-ghost --pr 158" in line for line in checked["lines"]),
             json.dumps(checked["lines"])[:300])
