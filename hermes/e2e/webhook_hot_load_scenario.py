from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import re
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlencode, urlsplit

import gateway_rules
import yaml
from faker_kit_hooks import Answered
from faker_kit_machine import PR_EVENTS, ROUTE_JOBS, github_events, identity_event, probed_events, route_url, routes, secret_env, session_route_name, session_secret, stale_route

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

EXIT_HOOKS = 6
REFUSAL = "Refusing to restart the gateway: 8 live session(s) would be interrupted"
PENDING_LINE = "faker-kit: webhook routes: "
SUBSCRIPTIONS = "webhook_subscriptions.json"
RESTART = ["-p", "default", "gateway", "restart"]
ROUTE_PATH = re.compile(r"^/p/(?P<profile>[^/]+)/webhooks/(?P<route>[^/]+)$")
ENV_REF = re.compile(r"\$\{([A-Za-z0-9_]+)\}")


def held_copies(bot: str, change: Callable[[dict], None]) -> dict[str, dict]:
    copies = {name: {**route, "events": list(route["events"]), "filters": [dict(f) for f in route["filters"]]} for name, route in routes(bot).items()}
    change(copies[f"{bot}-pr"])
    return copies


class PalReader:
    def __init__(self, home: Path, reads_dynamic: bool = True, pauses_job_after: int | None = None, held: dict[str, dict] | None = None, refuses_restart: bool = False,
                 clock: Callable[[], float] = time.time) -> None:
        self.home = home
        self.clock = clock
        self.reads_dynamic = reads_dynamic
        self.pauses_job_after = pauses_job_after
        self.held = held or {}
        self.refuses_restart = refuses_restart
        self.hits: list[tuple[str, int | str]] = []
        self.sent: list[tuple[str, str]] = []
        self.sent_before_start: list[int] = []
        self.starts = 0
        self.seen: set[tuple[str, str, str]] = set()
        self.fired: list[tuple[str, str, str]] = []
        self.quiet: list[tuple[str, str]] = []
        self.scripted: list[tuple[str, dict]] = []
        self.dropped: list[tuple[str, str, str, int]] = []
        self.window_open = False
        self.grouped: dict[tuple[str, str], tuple[str, str, str]] = {}
        self.restarts_seen = self.restarts()
        self.start()
        self.held = {}

    def restarts(self) -> int:
        log = self.home / "hermes-calls.log"
        return sum(1 for line in log.read_text().splitlines() if json.loads(line) == RESTART) if log.exists() else 0

    def env(self) -> dict[str, str]:
        path = self.home / ".env"
        lines = path.read_text().splitlines() if path.exists() else []
        return dict(line.split("=", 1) for line in lines if "=" in line)

    def start(self) -> None:
        self.starts += 1
        path = self.home / "config.yaml"
        config = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
        found = {**((((config.get("platforms") or {}).get("webhook") or {}).get("extra") or {}).get("routes") or {}), **self.held}
        env = self.env()
        self.static = {name: {k: ENV_REF.sub(lambda m: env.get(m.group(1), ""), v) if isinstance(v, str) else v for k, v in route.items()} for name, route in found.items()}
        self.routes = dict(self.static)
        self.dynamic: dict[str, dict] = {}
        self.stat_key: tuple | None = None
        self.reload_dynamic()

    @staticmethod
    def usable(secret: object) -> bool:
        return isinstance(secret, str) and bool(secret.strip())

    def reload_dynamic(self) -> None:
        path = self.home / SUBSCRIPTIONS
        try:
            info = path.stat()
        except FileNotFoundError:
            self.dynamic, self.routes, self.stat_key = {}, dict(self.static), None
            return
        key = (info.st_ino, info.st_mtime_ns, info.st_size, hashlib.sha256(path.read_bytes()).hexdigest())
        if key == self.stat_key:
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError:
            self.stat_key = key
            return
        if not isinstance(data, dict):
            self.stat_key = key
            return
        self.dynamic = {k: v for k, v in data.items() if isinstance(v, dict) and k not in self.static and self.usable(v.get("secret"))}
        self.routes = {**self.dynamic, **self.static}
        self.stat_key = key

    def answer(self, url: str, headers: dict[str, str], body: bytes) -> int | str:
        if self.restarts() != self.restarts_seen:
            self.restarts_seen = self.restarts()
            if not self.refuses_restart:
                self.start()
        if self.reads_dynamic:
            self.reload_dynamic()
        match = ROUTE_PATH.match(urlsplit(url).path)
        if not match:
            return 404
        route = self.routes.get(match["route"])
        if not route or route.get("profile", "default") != match["profile"]:
            return 404
        secret = route.get("secret")
        if not self.usable(secret):
            return 403
        if route.get("signature") == "gitlab":
            return self.answer_session(match, route, headers, body)
        if route.get("signature") == "generic":
            return self.answer_standard(match, route, headers, body)
        expected = "sha256=" + hmac.new(str(secret).encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, headers.get("X-Hub-Signature-256", "")):
            return 401
        event = headers.get("X-GitHub-Event")
        if route.get("events") and not gateway_rules.accepts(route, event):
            return Answered(200, json.dumps({"status": "ignored", "event": event}))
        payload = json.loads(body or b"{}")
        if not gateway_rules.filters_pass(route, payload, event):
            return Answered(200, json.dumps({"status": "ignored", "reason": "filter", "route": match["route"]}))
        delivery = headers.get("X-GitHub-Delivery")
        if delivery and route.get("cron_job"):
            if (match["profile"], match["route"], delivery) in self.seen:
                return Answered(200, json.dumps({"status": "duplicate", "delivery_id": delivery}))
            self.seen.add((match["profile"], match["route"], delivery))
        if route.get("cron_job") and not gateway_rules.wakes(route, payload, event):
            self.quiet.append((match["route"], event or ""))
            return Answered(202, json.dumps({"status": "recorded", "route": match["route"], "event": event}))
        if route.get("cron_job"):
            wake = (match["profile"], route["cron_job"], event or "")
            entity = self.entity(route.get("coalesce"), payload)
            if self.window_open and entity:
                self.grouped[match["route"], entity] = wake
                return Answered(202, json.dumps({"status": "coalesced", "route": match["route"], "event": event}))
            self.fire(*wake)
        return Answered(202, json.dumps({"status": "accepted", "route": match["route"], "event": event}))

    def answer_session(self, match: re.Match[str], route: dict, headers: dict[str, str], body: bytes) -> int | str:
        if not hmac.compare_digest(str(route["secret"]).encode(), headers.get("X-Gitlab-Token", "").encode()):
            return 404
        try:
            payload = json.loads(body)
        except ValueError:
            payload = dict(parse_qsl(body.decode("utf-8")))
        kept, payload = self.run_script(match["profile"], route.get("script"), payload)
        if not kept:
            return Answered(200, json.dumps({"status": "ignored", "reason": "script", "route": match["route"]}))
        self.scripted.append((match["route"], payload))
        if route.get("cron_job"):
            self.fire(match["profile"], route["cron_job"], payload.get("event_type", "unknown"))
        return Answered(202, json.dumps({"status": "accepted", "route": match["route"], "cron_job": route.get("cron_job")}))

    def answer_standard(self, match: re.Match[str], route: dict, headers: dict[str, str], body: bytes) -> int | str:
        ident, at, signature = (headers.get(name, "") for name in ("webhook-id", "webhook-timestamp", "webhook-signature"))
        expected = base64.b64encode(hmac.new(str(route["secret"]).encode(), f"{ident}.{at}.".encode() + body, hashlib.sha256).digest()).decode()
        if not (ident and at.isdigit() and abs(int(at) - self.clock()) <= 300 and hmac.compare_digest(f"v1,{expected}", signature)):
            return 404
        payload = json.loads(body)
        if not gateway_rules.filters_pass(route, payload, None):
            return Answered(200, json.dumps({"status": "ignored", "reason": "filter", "route": match["route"]}))
        if (match["profile"], match["route"], ident) in self.seen:
            return Answered(200, json.dumps({"status": "duplicate", "delivery_id": ident}))
        self.seen.add((match["profile"], match["route"], ident))
        if route.get("script"):
            kept, payload = self.run_script(match["profile"], route["script"], payload)
            if not kept:
                return Answered(200, json.dumps({"status": "ignored", "reason": "script", "route": match["route"]}))
        self.scripted.append((match["route"], payload))
        self.fire(match["profile"], route["cron_job"], match["route"])
        return Answered(202, json.dumps({"status": "accepted", "route": match["route"]}))

    def run_script(self, profile: str, script: object, payload: dict) -> tuple[bool, dict]:
        path = self.home / "profiles" / profile / "scripts" / str(script)
        if not script or not path.is_file():
            return False, payload
        done = subprocess.run([sys.executable, str(path)], input=json.dumps(payload), capture_output=True, text=True, timeout=30, cwd=str(path.parent), check=False,
                              env={"PATH": "/usr/bin:/bin", "HERMES_HOME": str(self.home)})
        out = done.stdout.strip()
        if done.returncode != 0 or not out or out == "[SILENT]":
            return False, payload
        try:
            changed = json.loads(out)
        except ValueError:
            return True, {**payload, "script_output": out}
        return (isinstance(changed, dict) and changed.get("[SILENT]") is not True, changed if isinstance(changed, dict) else payload)

    @staticmethod
    def entity(coalesce: object, payload: dict) -> str | None:
        if not isinstance(coalesce, dict):
            return None
        if not all(isinstance(coalesce.get(field), int) and coalesce[field] > 0 for field in ("window_seconds", "max_wait_seconds")):
            raise AssertionError(f"Pal refuses this coalesce block: {coalesce}")
        found: object = payload
        for part in str(coalesce["key"]).split("."):
            found = found.get(part) if isinstance(found, dict) else None
        return str(found) if found is not None else None

    def close_window(self) -> None:
        self.window_open = False
        pending, self.grouped = self.grouped, {}
        for wake in pending.values():
            self.fire(*wake)

    def fire(self, profile: str, job: str, event: str) -> None:
        folder = self.home / "profiles" / profile
        jobs = json.loads((folder / "jobs.json").read_text()) if (folder / "jobs.json").exists() else []
        named = [j for j in jobs if j["name"] == job]
        if len(named) != 1 or not named[0]["enabled"]:
            self.dropped.append((profile, job, event, len(named)))
            return
        ledger = json.loads((folder / "last-runs.json").read_text()) if (folder / "last-runs.json").exists() else {}
        count = ledger.get(named[0]["id"], {}).get("runs", 0) + 1
        ledger[named[0]["id"]] = {"runs": count, "last_run": f"{datetime.now().astimezone().isoformat(timespec='seconds')}  ok #{count}"}
        (folder / "last-runs.json").write_text(json.dumps(ledger, sort_keys=True))
        self.fired.append((profile, named[0]["id"], event))
        if self.pauses_job_after is not None and sum(1 for p, _, _ in self.fired if p == profile) >= self.pauses_job_after:
            named[0]["enabled"] = False
            (folder / "jobs.json").write_text(json.dumps(jobs, sort_keys=True))

    def __call__(self, url: str, headers: dict[str, str], body: bytes) -> int | str:
        result = self.answer(url, headers, body)
        self.hits.append((urlsplit(url).path, result))
        self.sent.append((urlsplit(url).path, headers.get("X-GitHub-Event", "")))
        self.sent_before_start.append(self.starts)
        return result


def block(name: str, entry: object) -> str:
    return "\n".join(json.dumps({name: entry}, indent=2, ensure_ascii=False).splitlines()[1:-2])


def read_env(home: Path) -> dict[str, str]:
    return {k: v.strip("\"'") for k, v in (line.split("=", 1) for line in (home / ".env").read_text().splitlines() if "=" in line)}


def stamp(path: Path) -> tuple[bytes, int, int]:
    info = path.stat()
    return path.read_bytes(), info.st_ino, info.st_mtime_ns


def hot_load_scenario(run: Run, machine_yaml: str) -> None:
    crm = ("add-project", "acme/crm", "--bot", "crm-bot", "--project", "crm")
    (run.team / "machine.yaml").write_text(machine_yaml)
    run.update_gh(lambda state: state.update({"repo": "acme/crm"}))
    store = run.hermes / SUBSCRIPTIONS
    config_path = run.hermes / "config.yaml"
    names = [f"crm-bot-{kind}" for kind in ROUTE_JOBS]
    shown: list[str] = []
    reader = PalReader(run.hermes)

    def add() -> tuple[int, dict]:
        code, out, err = run.kit(*crm, bot=None, post=reader)
        shown.extend([out, err])
        return code, (json.loads(out) if out.strip().startswith("{") else {})

    code, added = add()
    secret = read_env(run.hermes)[secret_env("crm-bot")]
    stored = json.loads(store.read_text()) if store.exists() else {}
    run.step("a gateway started before add-project, which read its static routes once, serves both new routes with a 2xx and no restart, and add-project says loaded hot",
             code == 0 and added.get("loaded") == "hot" and [h["ping"] for h in added["webhooks"]] == ["ok", "ok"] and added["webhooks_live"] is True
             and reader.restarts() == reader.restarts_seen == 0 and all(r in (200, 202) for _, r in reader.hits) and {p.rsplit("/", 1)[-1] for p, _ in reader.hits} == set(names)
             and not set(names) & set(reader.static), json.dumps([added.get("loaded"), reader.restarts(), reader.hits[:4]]))

    probe_hits = [(p, r) for p, r in reader.hits if p.endswith("-pr")]
    run.step("the hot-loaded pr subscription carries every PR_EVENTS event and the per-event probe, sent to the gateway that read the file after it started, reports each one delivered",
             stored["crm-bot-pr"]["events"] == routes("crm-bot")["crm-bot-pr"]["events"] and github_events(routes("crm-bot")["crm-bot-pr"]) == ["*"]
             and added["events"] == dict.fromkeys([*PR_EVENTS, "issues"], "delivered")
             and len(probe_hits) >= len(PR_EVENTS) + 2 and all(r in (200, 202) for _, r in probe_hits), json.dumps(added["events"])[:300])

    fields = {"events", "secret", "profile", "cron_job", "deliver", "prompt", "prompts", "wake", "filters", "coalesce", "managed_by"}
    session_name = session_route_name("crm-bot")
    session = stored.get(session_name, {})
    github_routes = {name: entry for name, entry in stored.items() if name != session_name}
    run.step("the subscriptions file is mode 0600 valid JSON with one entry per route carrying the reader's fields, the literal secret and the kit's marker; config.yaml holds no route and no secret",
             stat.S_IMODE(store.stat().st_mode) == 0o600 and sorted(github_routes) == sorted(names) and all(set(entry) == fields for entry in github_routes.values())
             and all(entry["secret"] == secret and entry["profile"] == "crm-bot" and entry["cron_job"] == "faker-kit-babysit" and entry["deliver"] == "log" for entry in github_routes.values())
             and stored["crm-bot-issues"]["filters"] == [{"field": "action", "equals": "labeled"}, {"field": "label.name", "equals": "faker:fix"}]
             and "routes" not in yaml.safe_load(config_path.read_text())["platforms"]["webhook"]["extra"] and secret not in config_path.read_text(),
             json.dumps({k: sorted(v) for k, v in stored.items()}))
    run.step("the session route is a kit-owned entry pinned to the gitlab token, with a secret derived from the bot's and never equal to it, a report script and the babysit job, and no event filter",
             set(session) == {"secret", "signature", "profile", "cron_job", "deliver", "prompt", "script", "managed_by"} and session["secret"] == session_secret(secret) != secret
             and session["signature"] == "gitlab" and session["script"] == "faker-kit-session-report.py" and session["cron_job"] == "faker-kit-babysit"
             and session["profile"] == "crm-bot" and session["managed_by"] == "faker-kit" and session["secret"] not in config_path.read_text(), json.dumps(sorted(session)))

    session_url = route_url("https://hermes.example.com", "crm-bot", session_name)
    github_signed = {"X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), b"{}", hashlib.sha256).hexdigest()}
    good = reader(session_url, {"X-Gitlab-Token": session["secret"]}, urlencode({"unit": "x", "launch": "0" * 16, "key": "0" * 32, "state": "working"}).encode())
    wrong = reader(session_url, {"X-Gitlab-Token": "0" * 64}, b"{}")
    bare = reader(session_url, {}, b"{}")
    own = reader(session_url, {"X-Gitlab-Token": secret, **github_signed}, b"{}")
    on_github = reader(route_url("https://hermes.example.com", "crm-bot", names[0]), {"X-Gitlab-Token": session["secret"]}, b"{}")
    run.step("the gateway that read the file after it started takes the session route's derived token, form body included, and answers 404 to a wrong token, no token, "
             "the bot's own secret and a GitHub signature; the derived token opens no GitHub route",
             good in (200, 202) and wrong == bare == own == 404 and on_github == 401 and reader.scripted == [], json.dumps([int(good), wrong, bare, own, on_github]))

    hook_urls = sorted(hook["config"]["url"] for hook in run.gh_now().get("hooks", []))
    run.step("add-project creates the pr and issues GitHub hooks only: the session route is never a GitHub hook, listed, created or repaired",
             len(hook_urls) == len(names) and not any(session_name in url for url in hook_urls) and all(url.endswith(name) for url, name in zip(hook_urls, sorted(names), strict=True)),
             json.dumps(hook_urls))

    first = stamp(store)
    code, again = add()
    run.step("running add-project again changes nothing in the subscriptions file: same bytes, same inode, same mtime, and it still says loaded hot",
             code == 0 and again.get("loaded") == "hot" and first == stamp(store) and reader.restarts() == 0, json.dumps([again.get("loaded"), first[1]]))

    foreign = {"deploy-hook": {"description": "someone else's", "events": ["push"], "secret": "not-the-kits", "prompt": "deploy {ref}", "created_at": "2026-01-01T00:00:00Z"},
               "crm-bot-mine": {"events": ["push"], "secret": "also-not-the-kits", "profile": "crm-bot"}}
    legacy = {"events": ["pull_request"], "secret": secret, "profile": "crm-bot", "cron_job": "faker-kit-babysit", "deliver": "log", "prompt": "old", "managed_by": "faker-kit"}
    seeded = json.dumps({**json.loads(store.read_text()), **foreign, "crm-bot-legacy": legacy}, indent=2, ensure_ascii=False)
    store.write_text(seeded)
    config = yaml.safe_load(config_path.read_text())
    config["platforms"]["webhook"]["extra"].setdefault("routes", {})["crm-bot-legacy"] = {"events": ["pull_request"], "profile": "crm-bot"}
    config_path.write_text(yaml.safe_dump(config, sort_keys=True))
    code, _ = add()
    pruned = store.read_text()
    left = json.loads(pruned)
    run.step("a stale route name is dropped from the subscriptions file and the static config in one pass, and entries the kit did not write survive byte for byte, a lookalike without its marker too",
             code == 0 and stale_route("crm-bot-legacy", "crm-bot") and "crm-bot-legacy" not in left
             and "crm-bot-legacy" not in yaml.safe_load(config_path.read_text())["platforms"]["webhook"]["extra"].get("routes", {})
             and all(block(name, entry) in seeded and block(name, entry) in pruned for name, entry in foreign.items())
             and sorted(left) == sorted([*names, session_name, *foreign]) and stat.S_IMODE(store.stat().st_mode) == 0o600, json.dumps(sorted(left)))

    settled = stamp(store)
    code, _ = add()
    run.step("a rerun with nothing to change after the prune writes nothing: same bytes, same inode, same mtime",
             code == 0 and settled == stamp(store) and reader.restarts() == 0, json.dumps(settled[1:]))

    store.write_bytes(b"[not an object")
    code, out, err = run.kit(*crm, bot=None, post=reader)
    shown.extend([out, err])
    run.step("a subscriptions file that is not a JSON object is left as it is, add-project names the file and fails the route layer with exit 6 without printing its content",
             code == EXIT_HOOKS and store.read_bytes() == b"[not an object" and "left it as it is" in err and "faker-kit: webhook route: crm-bot-pr is not in the webhook subscriptions" in err
             and "not an object\"" not in err and "[not an object" not in err, err.strip()[:300])

    logs = "".join(path.read_text() for path in (run.gh_log, run.hermes / "hermes-calls.log", run.claude_log) if path.exists())
    run.step("the fixture secret appears in no command output, no error text, no gh call and no hermes call of the whole run",
             secret not in "".join(shown) + logs, f"{len(shown)} outputs, {len(logs)} log bytes")


def fallback_scenario(run: Run, machine_yaml: str, agent_turn: dict[str, str], bootstrap: str) -> None:
    crm = ("add-project", "acme/crm", "--bot", "crm-bot", "--project", "crm")
    (run.team / "machine.yaml").write_text(machine_yaml)
    run.update_gh(lambda state: state.update({"repo": "acme/crm"}))
    deaf = PalReader(run.hermes, reads_dynamic=False)
    code, out, _err = run.kit(*crm, bot=None, post=deaf)
    owned = json.loads(out) if code == 0 else {}
    misses = [hit for hit in deaf.hits if hit[1] == 404]
    run.step("a gateway that never reads the subscriptions file is polled a bounded number of times, then restarted once, and the routes answer after it; the output says restart with the ping result",
             code == 0 and deaf.restarts() == 1 and owned["loaded"] == "restart (hot path failed: crm-bot-pr answered 404; crm-bot-issues answered 404)"
             and len(misses) == 2 * 6 and [h["ping"] for h in owned["webhooks"]] == ["ok", "ok"] and owned["webhooks_live"] is True and len(run.sleeps) <= 2 * 5 + 2 * 5,
             json.dumps([owned.get("loaded"), len(misses), len(run.sleeps)]))

    (run.hermes / SUBSCRIPTIONS).write_text("{}\n")
    fresh = PalReader(run.hermes, reads_dynamic=False)
    restarts = fresh.restarts()
    code, out, err = run.kit(*crm, bot=bootstrap, env=agent_turn, post=fresh)
    bot_turn = json.loads(out) if code == EXIT_HOOKS else {}
    run.step("a bot's turn that cannot load the routes hot does not restart the gateway, says no with the ping result, leaves webhooks_live false, "
             "names the owner command in one next line, and exits 6 naming the route layer",
             code == EXIT_HOOKS and err.count("faker-kit: webhook route: crm-bot-pr answered 404; crm-bot-issues answered 404") == 1 and fresh.restarts() == restarts
             and bot_turn["loaded"] == "no (hot path failed: crm-bot-pr answered 404; crm-bot-issues answered 404)" and bot_turn["webhooks_live"] is False
             and len(bot_turn["next"]) == 1 and "faker-kit gateway restart" in bot_turn["next"][0], out[:300])


def calls_of(run: Run) -> list[list[str]]:
    return [json.loads(line) for line in (run.hermes / "hermes-calls.log").read_text().splitlines()]


def delivery(reader: PalReader, bot: str, secret: str, event: str, payload: dict, delivery_id: str) -> int | str:
    body = json.dumps(payload).encode()
    headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery_id, "X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}
    return reader(f"http://127.0.0.1:8644/p/{bot}/webhooks/{bot}-pr", headers, body)


def layers_scenario(run: Run, machine_yaml: str, agent_turn: dict[str, str], bootstrap: str) -> None:
    crm = ("add-project", "acme/crm", "--bot", "crm-bot", "--project", "crm")
    (run.team / "machine.yaml").write_text(machine_yaml)
    run.update_gh(lambda state: state.update({"repo": "acme/crm"}))
    jobs_file = run.hermes / "profiles" / "crm-bot" / "jobs.json"
    names = ("route", "delivery", "wake")

    def states(out: dict) -> dict[str, str]:
        return {name: out["layers"][name]["state"] for name in names}

    def run_add(reader: PalReader, bot: str | None = None, env: dict[str, str] | None = None, post: Callable[[str, dict[str, str], bytes], int | str] | None = None) -> tuple[int, dict, str]:
        code, out, err = run.kit(*crm, bot=bot, env=env, post=post or reader)
        return code, json.loads(out) if out.strip().startswith("{") else {}, err

    reader = PalReader(run.hermes)
    code, added, err = run_add(reader)
    secret = read_env(run.hermes)[secret_env("crm-bot")]
    run.step("with a gateway that holds the kit's routes, add-project names three layers for the hook, each ok:"
             " the route is configured and answers, every event's probe is dropped by the route's filter, and the probes start no babysit run",
             code == 0 and states(added) == dict(zip(names, ("ok",) * 3, strict=True)) and added["hook_failures"] == [] and err == "" and reader.fired == [] and not reader.dropped,
             json.dumps(added.get("layers"))[:300])

    pr_probes = [event for path, event in reader.sent if path.endswith("-pr") and event != "ping"]
    identity = identity_event(routes("crm-bot")["crm-bot-pr"])
    run.step("a refresh posts the route's identity event and each pull request event once to the local listener and the route once through the public path, never every event twice",
             sorted(set(pr_probes)) == sorted([*PR_EVENTS, identity]) and len(pr_probes) == len(PR_EVENTS) + 2 and pr_probes[0] == identity,
             json.dumps({event: pr_probes.count(event) for event in sorted(set(pr_probes))}))

    def wrong_signature(url: str, headers: dict[str, str], body: bytes) -> int | str:
        return guarded(url, {**headers, "X-Hub-Signature-256": "sha256=" + "0" * 64}, body)

    guarded = PalReader(run.hermes)
    code, rejected, err = run_add(guarded, bootstrap, agent_turn, wrong_signature)
    run.step("a route that rejects the kit's signature fails the route and delivery layers with exit 6, and no probe starts a run",
             code == EXIT_HOOKS and states(rejected)["route"] == "failed" and states(rejected)["delivery"] == "failed" and set(rejected["events"].values()) == {"not delivered"}
             and guarded.fired == [] and secret not in err, json.dumps([code, rejected.get("events", {}).get("pull_request"), err.strip()[:160]]))

    unreachable = PalReader(run.hermes)
    code, silent, err = run_add(unreachable, bootstrap, agent_turn, lambda *_: "connection refused")
    run.step("a gateway that answers nothing fails the route layer with exit 6 and starts no run",
             code == EXIT_HOOKS and states(silent)["route"] == "failed" and unreachable.fired == [] and "connection refused" in err, json.dumps([code, err.strip()[:160]]))

    def stale_gateway() -> PalReader:
        return PalReader(run.hermes, held=held_copies("crm-bot", lambda route: route.update(events=[event for event in route["events"] if event not in ("*", "pull_request")])))

    stale = stale_gateway()
    restarts = stale.restarts()
    code, broken, err = run_add(stale, bootstrap, agent_turn)
    run.step("a gateway that holds a route without pull_request answers 200 ignored where the kit expects 202: from a bot's turn add-project does not restart it,"
             " marks the event ignored with the reason, reports the delivery layer pending, prints one line saying the routes become current at the next restart, and exits 0",
             code == 0 and states(broken) == {"route": "ok", "delivery": "pending", "wake": "ok"} and broken["hook_failures"] == []
             and broken["events"]["pull_request"] == "ignored: the loaded route does not list pull_request" and broken["events"]["push"] == "delivered"
             and err.count("faker-kit: webhook routes: ") == 1 and "become current at its next restart" in err and "a bot's turn never restarts the gateway" in err
             and "faker-kit gateway restart" in err and any("faker-kit gateway restart" in step for step in broken["next"]) and stale.restarts() == restarts and secret not in err,
             json.dumps([broken.get("events", {}).get("pull_request"), err.strip()[:300]]))

    stale = stale_gateway()
    restarts = stale.restarts()
    code, healed, err = run_add(stale)
    run.step("the same stale gateway under the owner's shell is restarted once, the kit's routes load, every event is accepted, and add-project exits 0 with all three layers ok",
             code == 0 and stale.restarts() == restarts + 1 and states(healed) == dict(zip(names, ("ok",) * 3, strict=True)) and healed["events_reloaded"].startswith("restart")
             and set(healed["events"].values()) == {"delivered"} and healed["hook_failures"] == [], json.dumps(healed.get("events"))[:200])

    def predecessor_gateway() -> PalReader:
        return PalReader(run.hermes, held=held_copies("crm-bot", lambda route: route.update(events=list(PR_EVENTS), filters=[])))

    def event_probes(reader: PalReader, started: int) -> set[str]:
        return {event for (path, event), at in zip(reader.sent, reader.sent_before_start, strict=True) if at == started and path.endswith("-pr") and event != "ping"}

    old = predecessor_gateway()
    restarts = old.restarts()
    code, withheld, err = run_add(old, bootstrap, agent_turn)
    run.step("a gateway that started before the kit gave the pr route its probe filter is asked only the route's identity event: no pull request event is probed,"
             " no run starts, the delivery layer is pending with one step left and exit 0, and a bot's turn does not restart the gateway",
             code == 0 and withheld["hook_failures"] == [] and states(withheld)["delivery"] == "pending" and old.fired == [] and not old.dropped and event_probes(old, 1) == {identity}
             and {withheld["events"][event] for event in PR_EVENTS} == {"ignored: the loaded route is not the kit's current definition, so no probe was sent"}
             and withheld["events"]["issues"] == "delivered"
             and any("faker-kit gateway restart" in step for step in withheld["next"]) and old.restarts() == restarts and secret not in err,
             json.dumps([code, sorted(event_probes(old, 1)), withheld.get("events", {}).get("pull_request")]))

    old = predecessor_gateway()
    restarts = old.restarts()
    code, repaired, err = run_add(old)
    run.step("the same gateway under the owner's shell is restarted once before any pull request event is probed, then every event is delivered, no run starts, and add-project exits 0",
             code == 0 and old.restarts() == restarts + 1 and old.fired == [] and not old.dropped and event_probes(old, 1) == {identity} and set(PR_EVENTS) <= event_probes(old, 2)
             and set(repaired["events"].values()) == {"delivered"} and repaired["hook_failures"] == [], json.dumps([code, sorted(event_probes(old, 1)), repaired.get("events")])[:300])

    overloaded = PalReader(run.hermes, pauses_job_after=1)
    resumes_before = sum("resume" in call for call in calls_of(run))
    code, probed, err = run_add(overloaded)
    babysit = next(job for job in json.loads(jobs_file.read_text()) if job["name"] == "faker-kit-babysit")
    run.step("a gateway that pauses the babysit job after its first run never sees one from a refresh: the job stays enabled, add-project calls no cron resume,"
             " reports the wake layer ok, and exits 0",
             code == 0 and overloaded.fired == [] and babysit["enabled"] is True and sum("resume" in call for call in calls_of(run)) == resumes_before and states(probed)["wake"] == "ok"
             and probed["hook_failures"] == [], json.dumps([code, babysit["enabled"], probed.get("layers", {}).get("wake"), err.strip()[:160]]))

    bystander = run.hermes / "profiles" / "bystander"
    bystander.mkdir(parents=True, exist_ok=True)
    foreign = [{"id": f"x-{i}", "name": "faker-kit-babysit", "schedule": "every 30m", "prompt": "not the kit's", "enabled": True} for i in range(2)]
    (bystander / "jobs.json").write_text(json.dumps(foreign, sort_keys=True))
    registered = json.loads(jobs_file.read_text())
    mine = [{"id": f"mine-{i}", "name": "my-own-job", "schedule": "every 1d", "prompt": "mine", "enabled": True} for i in range(2)]
    copy = {**next(job for job in registered if job["name"] == "faker-kit-babysit"), "id": "copy-1"}
    jobs_file.write_text(json.dumps([*registered, copy, *mine], sort_keys=True))
    (run.hermes / "profiles" / "crm-bot" / "last-runs.json").unlink(missing_ok=True)
    fresh = PalReader(run.hermes)
    stuck = delivery(fresh, "crm-bot", secret, "pull_request", {"action": "closed", "pull_request": {"number": 5, "merged": True}}, "delivery-before")
    run.step("with two jobs named faker-kit-babysit the gateway still answers 202 to a pull_request closed delivery and starts nothing, which is how a merge went unseen",
             stuck == 202 and fresh.fired == [] and fresh.dropped == [("crm-bot", "faker-kit-babysit", "pull_request", 2)], json.dumps(fresh.dropped))

    others_before = (bystander / "jobs.json").read_bytes()
    calls_before = len(calls_of(run))
    code, deduped, err = run_add(fresh, bootstrap, agent_turn)
    after = json.loads(jobs_file.read_text())
    removes = [call for call in calls_of(run)[calls_before:] if "remove" in call]
    run.step("add-project reduces the copies to exactly one babysit job through the kit's registration with one cron remove for the extra id,"
             " reports it, leaves the bot's own jobs and another bot's duplicates alone, and the wake layer is ok",
             code == 0 and deduped["jobs_duplicates_removed"] == ["faker-kit-babysit"] and [j["name"] for j in after].count("faker-kit-babysit") == 1
             and [j["id"] for j in after if j["name"] == "my-own-job"] == ["mine-0", "mine-1"] and (bystander / "jobs.json").read_bytes() == others_before
             and len(removes) == 1 and removes[0][-1] in ("copy-1", next(j["id"] for j in registered if j["name"] == "faker-kit-babysit")) and states(deduped)["wake"] == "ok",
             json.dumps([deduped.get("jobs_duplicates_removed"), [j["id"] for j in after], removes]))

    again = len(calls_of(run))
    code, settled, _err = run_add(fresh, bootstrap, agent_turn)
    later = calls_of(run)[again:]
    run.step("a second add-project after the reduction removes nothing and reports no duplicates",
             code == 0 and "jobs_duplicates_removed" not in settled and not any("remove" in call for call in later), json.dumps(settled.get("jobs_duplicates_removed")))

    kept = json.loads(jobs_file.read_text())
    renamed = [{**job, "name": "Babysit this project"} if job["name"] == "faker-kit-babysit" else job for job in kept]
    stray = {**next(job for job in renamed if job["name"] == "Babysit this project"), "id": "stray-1"}
    jobs_file.write_text(json.dumps([stray, *renamed], sort_keys=True))
    code, adopted, err = run_add(fresh, bootstrap, agent_turn)
    healed = [job for job in json.loads(jobs_file.read_text()) if job.get("script") == "faker-kit-babysit-gate.py"]
    run.step("copies of the babysit job that Hermes stored under a title of its own are recognized by the kit's gate script: one is renamed back, the rest are removed, none is created",
             code == 0 and [job["name"] for job in healed] == ["faker-kit-babysit"] and healed[0]["id"] in {job["id"] for job in [stray, *kept]}
             and adopted["jobs_duplicates_removed"] == ["faker-kit-babysit"],
             json.dumps([[(j["id"], j["name"]) for j in healed], adopted.get("jobs_duplicates_removed"), err[-200:]]))

    fired = len(fresh.fired)
    closed = {"action": "closed", "pull_request": {"number": 5, "merged": True}, "repository": {"full_name": "acme/crm"}}
    first = delivery(fresh, "crm-bot", secret, "pull_request", closed, "delivery-after")
    replay = delivery(fresh, "crm-bot", secret, "pull_request", closed, "delivery-after")
    run.step("a signed pull_request closed delivery on the kit's route answers 202 and wakes the bot's job exactly once,"
             " and GitHub's redelivery of the same delivery id is answered 200 duplicate and wakes nothing more",
             first == 202 and replay == 200 and json.loads(replay.body)["status"] == "duplicate" and len(fresh.fired) == fired + 1 and fresh.fired[-1][0] == "crm-bot",
             json.dumps([first, replay, len(fresh.fired) - fired]))

    fired = len(fresh.fired)
    fresh.window_open = True
    red, done = {"conclusion": "failure"}, {"action": "completed"}
    events = (("check_run", {**done, "check_run": red}), ("check_run", {**done, "check_run": red}), ("workflow_run", {**done, "workflow_run": red}),
              ("check_suite", {**done, "check_suite": red}), ("push", {"ref": "refs/heads/main"}))
    burst = [delivery(fresh, "crm-bot", secret, event, {"repository": {"full_name": "acme/crm"}, **body}, f"burst-{number}") for number, (event, body) in enumerate(events)]
    during = len(fresh.fired) - fired
    fresh.close_window()
    run.step("five GitHub events on one repository inside the route's quiet window wake the bot's job once, with the latest event, because the route groups by repository",
             burst == [202] * 5 and during == 0 and len(fresh.fired) == fired + 1 and fresh.fired[-1][0] == "crm-bot" and fresh.fired[-1][2] == "push",
             json.dumps([burst, during, len(fresh.fired) - fired]))
    fired = len(fresh.fired)
    green = delivery(fresh, "crm-bot", secret, "check_run", {"repository": {"full_name": "acme/crm"}, **done, "check_run": {"conclusion": "success"}}, "green-1")
    starred = delivery(fresh, "crm-bot", secret, "star", {"repository": {"full_name": "acme/crm"}, "action": "created"}, "star-1")
    run.step("one passed check and an event type the kit has no rule for are recorded by the gateway and start no job",
             [json.loads(answer.body)["status"] for answer in (green, starred)] == ["recorded"] * 2 and len(fresh.fired) == fired, json.dumps([green, starred]))

    registered = json.loads(jobs_file.read_text())
    jobs_file.write_text(json.dumps([*registered, {**next(j for j in registered if j["name"] == "faker-kit-babysit"), "id": "copy-2"}], sort_keys=True))
    others_before = (bystander / "jobs.json").read_bytes()
    removed_before = sum("remove" in call for call in calls_of(run))
    run.update_gh(lambda state: state.update({"repo": "acme/shop"}))
    store = run.hermes / SUBSCRIPTIONS
    kit_routes = json.loads(store.read_text())
    store.write_text(json.dumps({name: {k: v for k, v in entry.items() if k != "coalesce"} for name, entry in kit_routes.items()}))
    code, out, err = run.kit("install", "--config", str(run.team / "machine.yaml"), bot=None, post=fresh)
    refreshed_routes = json.loads(store.read_text())
    run.step("a refresh also rewrites the routes of a bot that has webhooks but is not in the machine file, with the same secret",
             code == 0 and {name: refreshed_routes.get(name) for name in routes("crm-bot")} == {name: kit_routes[name] for name in routes("crm-bot")},
             json.dumps(sorted(refreshed_routes)))
    installed = json.loads(out) if out.strip().startswith("{") else {}
    run.step("a refresh (install of the kept machine file) also leaves exactly one babysit job for the bot with the copy, removes one job and no more, and leaves the other bot's jobs byte for byte",
             code == 0 and [j["name"] for j in json.loads(jobs_file.read_text())].count("faker-kit-babysit") == 1 and sum("remove" in call for call in calls_of(run)) == removed_before + 1
             and (bystander / "jobs.json").read_bytes() == others_before and "hook_failures" not in installed, f"{code} {err.strip()[:200]}")


def sent(event: str, payload: dict) -> tuple[str, dict]:
    return event, {"repository": {"full_name": "acme/crm"}, **payload}


EVENT_TABLE = (
    ("pull_request merged", *sent("pull_request", {"action": "closed", "pull_request": {"number": 7, "merged": True}})),
    ("pull_request closed unmerged", *sent("pull_request", {"action": "closed", "pull_request": {"number": 8, "merged": False}})),
    ("pull_request_review", *sent("pull_request_review", {"action": "submitted", "review": {"state": "changes_requested"}, "pull_request": {"number": 7}})),
    ("check_suite failure", *sent("check_suite", {"action": "completed", "check_suite": {"conclusion": "failure", "pull_requests": [{"number": 7}]}})),
    ("check_run failure", *sent("check_run", {"action": "completed", "check_run": {"conclusion": "failure", "pull_requests": [{"number": 7}]}})),
    ("workflow_run", *sent("workflow_run", {"action": "completed", "workflow_run": {"conclusion": "failure", "event": "pull_request"}})),
    ("push", *sent("push", {"ref": "refs/heads/claude/unit", "after": "abc123"})),
    ("conflict on another PR (default branch moved)", *sent("push", {"ref": "refs/heads/main", "after": "def456"})),
)


def events_scenario(run: Run, machine_yaml: str) -> None:
    own = re.sub(r"- bot: \S+\n    project: shop\n    repo: \S+", "- bot: crm-bot\n    project: crm\n    repo: acme/crm", machine_yaml)
    (run.team / "machine.yaml").write_text(own)
    run.update_gh(lambda state: state.update({"repo": "acme/crm"}))
    reader = PalReader(run.hermes)
    code, _, err = run.kit("add-project", "acme/crm", "--bot", "crm-bot", "--project", "crm", bot=None, post=reader)
    secret = read_env(run.hermes)[secret_env("crm-bot")]
    run.step("events: a project added after the gateway started is served by the hot-loaded route with no restart", code == 0 and reader.restarts() == 0, err.strip()[:200])
    for index, (label, event, payload) in enumerate(EVENT_TABLE):
        fired = len(reader.fired)
        answer = delivery_of(reader, secret, event, payload, f"table-{index}")
        run.step(f"events: a signed {label} delivery answers 202 and wakes crm-bot's babysit job once",
                 answer == 202 and len(reader.fired) == fired + 1 and reader.fired[-1][0] == "crm-bot" and reader.fired[-1][2] == event, json.dumps([answer, len(reader.fired) - fired]))
    run.kit("install", "--config", str(run.team / "machine.yaml"), bot=None, post=reader)
    status = host_status(run, reader)
    row = next(r for r in status["data"]["projects"] if r["project"] == "crm")
    run.step("events: host status reports every event of every route per layer (github, gateway, public) and none is not delivered",
             set(row["event_layers"]) == {*PR_EVENTS, "issues"} and all(set(v) == {"github", "gateway", "public"} for v in row["event_layers"].values())
             and all(v["github"] == v["gateway"] == "delivered" for k, v in row["event_layers"].items() if k in PR_EVENTS), json.dumps(row["event_layers"])[:300])
    stale = PalReader(run.hermes, held=held_copies("crm-bot", lambda route: route.update(events=[e for e in route["events"] if e not in ("*", "check_run")])))
    status = host_status(run, stale)
    row = next(r for r in status["data"]["projects"] if r["project"] == "crm")
    restarts = stale.restarts()
    code, _, err = run.kit("install", "--config", str(run.team / "machine.yaml"), bot=None, post=stale)
    run.step("events: with a gateway whose route lost check_run, host status says not delivered at the gateway layer and refresh restarts the gateway once, loads the route and exits 0",
             row["event_layers"]["check_run"]["gateway"] == "not delivered" and row["event_layers"]["push"]["gateway"] == "delivered"
             and code == 0 and stale.restarts() == restarts + 1 and "faker-kit: webhook" not in err, err.strip()[:300])

    old = PalReader(run.hermes, held=held_copies("crm-bot", lambda route: route.update(events=list(PR_EVENTS), filters=[])))
    status = host_status(run, old)
    row = next(r for r in status["data"]["projects"] if r["project"] == "crm")
    restarts = old.restarts()
    code, _, err = run.kit("install", "--config", str(run.team / "machine.yaml"), bot=None, post=old)
    probed = {event for (path, event), at in zip(old.sent, old.sent_before_start, strict=True) if path.endswith("-pr") and event != "ping" and at == 1}
    run.step("events: with a gateway that started before the kit gave the pr route its probe filter, host status and refresh ask only the identity event,"
             " refresh restarts the gateway once, and no run starts",
             old.fired == [] and not old.dropped and probed == {identity_event(routes("crm-bot")["crm-bot-pr"])} and row["event_layers"]["push"]["gateway"] == "not delivered"
             and code == 0 and old.restarts() == restarts + 1, json.dumps([code, sorted(probed), err.strip()[:200]]))


def delivery_of(reader: PalReader, secret: str, event: str, payload: dict, delivery_id: str) -> int | str:
    body = json.dumps(payload).encode()
    headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery_id, "X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}
    return reader("http://127.0.0.1:8644/p/crm-bot/webhooks/crm-bot-pr", headers, body)


def host_status(run: Run, reader: PalReader) -> dict:
    _code, out, _err = run.kit("host", "status", bot=None, post=reader)
    return json.loads(out)


def upgrade_scenario(run: Run, machine_yaml: str, agent_turn: dict[str, str], bootstrap: str) -> None:
    bots = (("crm-bot", "crm", "acme/crm"), ("outlet-bot", "outlet", "acme/outlet"))
    listed = "".join(f"  - bot: {bot}\n    project: {project}\n    repo: {repo}\n" for bot, project, repo in bots)
    machine = re.sub(r"projects:\n(?:  .*\n)+", "projects:\n" + listed, machine_yaml)
    machine_file = run.team / "machine.yaml"
    machine_file.write_text(machine)
    config_path, store = run.hermes / "config.yaml", run.hermes / SUBSCRIPTIONS
    operator = {"deploy-route": {"events": ["push"], "secret": "operator-secret", "profile": "default", "cron_job": "deploys", "deliver": "log", "prompt": "deploy", "filters": []}}
    refused = {"E2E_GATEWAY_FAIL": REFUSAL}

    def install(post: PalReader, env: dict[str, str] | None = None, bot: str | None = None) -> tuple[int, str, str]:
        return run.kit("install", "--config", str(machine_file), bot=bot, env=env, post=post)

    def restart_calls() -> int:
        return sum(1 for call in calls_of(run) if call == RESTART)

    def serve_both(state: dict) -> None:
        twin = copy.deepcopy({key: value for key, value in state.items() if key != "alt"})
        twin["repo"] = "acme/outlet"
        state.update(repo="acme/crm", alt={"acme/outlet": twin})

    run.update_gh(serve_both)
    for bot, project, repo in bots:
        code, _, err = run.kit("add-project", repo, "--bot", bot, "--project", project, bot=None, post=PalReader(run.hermes))
        assert code == 0, err
    secrets = {bot: read_env(run.hermes)[secret_env(bot)] for bot, _, _ in bots}
    predecessor = {bot: held_copies(bot, lambda route: route.update(events=probed_events(route))) for bot, _, _ in bots}
    config = yaml.safe_load(config_path.read_text())
    config["platforms"]["webhook"]["extra"]["routes"] = {**{name: route for bot in predecessor for name, route in predecessor[bot].items()}, **operator}
    config_path.write_text(yaml.safe_dump(config, sort_keys=True))
    store.write_text(json.dumps({name: {**route, "secret": secrets[bot], "managed_by": "faker-kit"} for bot in predecessor for name, route in predecessor[bot].items()}, indent=2) + "\n")
    store.chmod(0o600)
    names = [name for bot in predecessor for name in predecessor[bot]]

    gateway = PalReader(run.hermes, refuses_restart=True)
    before = restart_calls()
    code, out, err = install(gateway, refused)
    current = json.loads(store.read_text())
    config_now = yaml.safe_load(config_path.read_text())["platforms"]["webhook"]
    pending = [line for line in err.splitlines() if line.startswith(PENDING_LINE)]
    run.step("upgrade: a gateway that still holds the old static copies and refuses to restart gets one restart attempt for two projects, and install exits 0 with one line per machine"
             " that says the routes become current at the next restart, why none happened, and the one command to run",
             code == 0 and restart_calls() == before + 1 and len(pending) == 1 and "become current at its next restart" in pending[0] and REFUSAL in pending[0]
             and "faker-kit gateway restart" in pending[0] and "hook_failures" not in out and "faker-kit: webhook " not in err.replace(pending[0], ""),
             json.dumps([code, restart_calls() - before, pending, err.strip()[-300:]]))

    identities = {identity_event(routes(bot)[f"{bot}-pr"]) for bot, _, _ in bots}
    probed = {event for path, event in gateway.sent if path.endswith("-pr") and event != "ping"}
    run.step("upgrade: while it holds the old copies the gateway is asked only each pr route's identity event, so no pull request event is probed and no babysit run starts",
             gateway.fired == [] and not gateway.dropped and probed == identities, json.dumps(sorted(probed)))

    logs = "".join(path.read_text() for path in (run.gh_log, run.hermes / "hermes-calls.log") if path.exists())
    run.step("upgrade: the kit's routes now live only in the subscriptions file at the current definition, config.yaml keeps the platform enabled with its host and port"
             " and the operator's own route byte for byte, and no secret reached config.yaml, the output or the logs",
             sorted(current) == sorted([*names, *(session_route_name(bot) for bot in predecessor)])
             and all(current[name]["events"] == routes(bot)[name]["events"] for bot in predecessor for name in predecessor[bot])
             and stat.S_IMODE(store.stat().st_mode) == 0o600 and config_now["enabled"] is True and config_now["extra"].get("host") and config_now["extra"].get("port")
             and config_now["extra"]["routes"] == operator and not any(secret in config_path.read_text() + out + err + logs for secret in secrets.values()),
             json.dumps([sorted(config_now["extra"]), sorted(config_now["extra"].get("routes", {}))]))

    settled = (config_path.read_bytes(), stamp(store))
    calls_before = len(calls_of(run))
    code, _, err = install(gateway, refused)
    config_calls = [call for call in calls_of(run)[calls_before:] if call[:3] == ["-p", "default", "config"]]
    run.step("upgrade: a second run changes no byte of config.yaml or the subscriptions file, makes no config call, and still reports the one line while the gateway holds its old copies",
             code == 0 and settled == (config_path.read_bytes(), stamp(store)) and config_calls == [] and err.count(PENDING_LINE) == 1, json.dumps([code, config_calls, err.strip()[-200:]]))

    before = restart_calls()
    code, out, err = run.kit("add-project", "acme/crm", "--bot", "crm-bot", "--project", "crm", bot=bootstrap, env=agent_turn, post=gateway)
    run.step("upgrade: add-project from a bot's turn in the same state makes no restart attempt, names that reason in the one line, and exits 0",
             code == 0 and restart_calls() == before and err.count(PENDING_LINE) == 1 and "a bot's turn never restarts the gateway" in err, err.strip()[-300:])

    wiring = {"monotonic": lambda: run.clock, "process_rows": lambda: ""}

    def spawn(run_id: str, drain: int) -> None:
        run.kit("gateway", "restart", "--worker", "--run-id", run_id, "--drain", str(drain), bot=bootstrap, env=agent_turn, post=gateway, wiring=wiring)

    before = restart_calls()
    code, line, err = run.kit("gateway", "restart", "--drain", "0", bot=bootstrap, env=agent_turn, post=gateway, wiring={**wiring, "gateway_spawn": spawn})
    restarted = PalReader(run.hermes)
    code_after, out, err_after = install(restarted)
    run.step("upgrade: the one named step, faker-kit gateway restart, restarts the gateway, after which every route of every project is current and refresh is quiet with no further restart",
             code == 0 and line.startswith("gateway restart ok") and code_after == 0 and err_after == "" and restart_calls() == before + 1
             and restarted.static.keys() == operator.keys() and restarted.fired == [], json.dumps([line.strip()[:120], err_after.strip()[:200]]))

    def older(name: str, entry: dict) -> dict:
        if not name.endswith("-pr"):
            return entry
        return {**entry, "events": [event for event in entry["events"] if event not in ("*", "pull_request", identity_event(entry))], "filters": []}

    live = PalReader(run.hermes)
    stored = json.loads(store.read_text())
    store.write_text(json.dumps({name: older(name, entry) for name, entry in stored.items()}, indent=2) + "\n")
    closed = {"action": "closed", "pull_request": {"number": 9, "merged": True}, "repository": {"full_name": "acme/crm"}}
    unseen = delivery(live, "crm-bot", secrets["crm-bot"], "pull_request", closed, "before-definition-change")
    before = restart_calls()
    code, out, err = install(live)
    seen = delivery(live, "crm-bot", secrets["crm-bot"], "pull_request", closed, "after-definition-change")
    run.step("upgrade: with the routes in the subscriptions file only, a change of the kit's route definition is live at the next event with zero restarts: the old definition ignored"
             " a pull request event, the refresh rewrites it, the gateway then accepts the event and wakes the bot, and install exits 0 with nothing left to do",
             unseen == 200 and code == 0 and err == "" and restart_calls() == before and seen == 202 and live.fired[-1][0] == "crm-bot"
             and json.loads(store.read_text())["crm-bot-pr"]["events"] == routes("crm-bot")["crm-bot-pr"]["events"], json.dumps([unseen, seen, err.strip()[:200]]))

    final = (config_path.read_bytes(), stamp(store))
    code, _, err = install(live)
    run.step("upgrade: a run with nothing to change writes nothing and restarts nothing",
             code == 0 and final == (config_path.read_bytes(), stamp(store)) and restart_calls() == before and err == "", err.strip()[:200])
