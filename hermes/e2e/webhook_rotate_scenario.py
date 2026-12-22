from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.server
import json
import os
import pty
import re
import stat
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import parse_qsl

from kanban_scenario import BOT, CHIEF, PROJECT, Board, ledger
from pickup_scenario import card_body, cron
from t3code_scenario import GOOD as T3_GOOD
from t3code_scenario import dispatch
from webhook_heal_scenario import BASE, BOOTSTRAP, DOWN, Bed, machine_yaml
from webhook_hot_load_scenario import PalReader, read_env

if TYPE_CHECKING:
    from run_dispatch_e2e import Ctx, Run

KIT_BIN = Path(__file__).resolve().parent.parent / "bin" / "faker_kit.py"
SUBSCRIPTIONS = "webhook_subscriptions.json"
KINDS = ("pr", "issues")
STATUS = re.compile(r"X-Gitlab-Token: ([0-9a-f]{64})' -d 'unit=[a-z0-9-]+&launch=([0-9a-f]{16})&key=([0-9a-f]{32})&")
FLAKY_GH = r'''
import json, pathlib, subprocess, sys
here = pathlib.Path(__file__).resolve().parent
args = sys.argv[1:]
body = sys.stdin.read() if "--input" in args else ""
if "PATCH" in args:
    hook = next(a for a in args if "/hooks/" in a).rsplit("/", 1)[-1]
    with (here / "patched.jsonl").open("a") as out:
        out.write(body + "\n")
    rules = json.loads((here / "rules.json").read_text()) if (here / "rules.json").exists() else {}
    seen = json.loads((here / "seen.json").read_text()) if (here / "seen.json").exists() else {}
    seen[hook] = seen.get(hook, 0) + 1
    (here / "seen.json").write_text(json.dumps(seen))
    if seen[hook] in rules.get(hook, []):
        print("gh: Validation Failed (HTTP 422) " + body, file=sys.stderr)
        sys.exit(1)
done = subprocess.run([str(here / "gh-real"), *args], input=body, text=True, capture_output=True)
sys.stdout.write(done.stdout)
sys.stderr.write(done.stderr)
sys.exit(done.returncode)
'''


def env_key(bot: str) -> str:
    return "FAKER_KIT_WEBHOOK_SECRET_" + bot.upper().replace("-", "_")


def derived(value: str) -> str:
    return hmac.new(value.encode(), b"faker-kit session route v1", hashlib.sha256).hexdigest()


def route_names(bot: str) -> list[str]:
    return [f"{bot}-{kind}" for kind in KINDS]


def address(bot: str, name: str) -> str:
    return f"{BASE}/p/{bot}/webhooks/{name}"


def webhook_rotate_scenario(c: Ctx) -> None:
    rotation_steps(c.run("rotate"))
    launch_steps(c.run("rotate-launch"))


def rotation_steps(run: Run) -> None:
    bed = Bed(run)
    aa, bb = "aa-bot", "bb-bot"
    env_path, store_path = run.hermes / ".env", run.hermes / SUBSCRIPTIONS
    outputs: list[str] = []
    values: set[str] = set()

    for bot, (_, where) in bed.bots.items():
        bed.gh(where, lambda state, bot=bot: [h["config"].update(secret=bed.secret(bot)) for h in state["hooks"]])
    assert bed.heal()[0] == 0
    (run.bin / "gh").rename(run.bin / "gh-real")
    run.write_exec("gh", FLAKY_GH)

    def value(bot: str = aa) -> str:
        found = read_env(run.hermes)[env_key(bot)]
        values.update((found, derived(found)))
        return found

    def rules(**failing: list[int]) -> None:
        (run.bin / "rules.json").write_text(json.dumps({key.removeprefix("h"): at for key, at in failing.items()}))
        (run.bin / "seen.json").unlink(missing_ok=True)

    def command(*argv: str, bot: str | None = aa, post: object = None) -> tuple[int, str, str]:
        try:
            done = run.kit("webhooks", *argv, bot=bot, post=post or bed.net)
        except SystemExit as stop:
            done = (int(stop.code or 0), "", f"the faker-kit command line rejected `webhooks {' '.join(argv)}` with exit {stop.code}")
        outputs.append(done[1] + done[2])
        return done

    def rotate(*flags: str, bot: str | None = aa, post: object = None) -> tuple[int, str, str]:
        return command("rotate", *flags, bot=bot, post=post)

    def entries(bot: str) -> dict:
        return {name: entry for name, entry in json.loads(store_path.read_text()).items() if entry["profile"] == bot}

    def hooks(bot: str) -> list[dict]:
        return bed.repo_state(bed.bots[bot][1])["hooks"]

    def on_one_value(bot: str, expected: str) -> bool:
        stored = entries(bot)
        session = stored.pop(f"{bot}-session")
        return (value(bot) == expected and session["secret"] == derived(expected) and {e["secret"] for e in stored.values()} == {expected}
                and sorted(stored) == sorted(route_names(bot)) and {h["config"]["secret"] for h in hooks(bot)} == {expected})

    def signed(bot: str, secret: str, event: str = "pull_request", to: str | None = None) -> int:
        name = f"{to or bot}-pr"
        body = json.dumps({"repository": {"full_name": bed.bots[bot][1]}, "action": "opened"}).encode()
        headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": hashlib.sha256(f"{bot}{name}{secret}{len(bed.reader.hits)}".encode()).hexdigest(),
                   "X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}
        return int(bed.reader(address(to or bot, name), headers, body))

    def session_hit(bot: str, token: str) -> int:
        return int(bed.reader(address(bot, f"{bot}-session"), {"X-Gitlab-Token": token}, b"{}"))

    def others() -> str:
        return json.dumps([[value(bot), entries(bot), hooks(bot)] for bot in (bb, "cc-bot")], sort_keys=True)

    old = value()
    untouched = others()
    before = (signed(aa, old), session_hit(aa, derived(old)))
    raised = run.kit("andon", "raise", "a", "value", "leaked", bot=aa)
    done = rotate()
    out = json.loads(done[1]) if done[0] == 0 else {}
    new = value()
    run.step("webhook rotate: a project bot's one command renews the stored value, every gateway route with the session route, and both GitHub hooks, while its andon cord stays up",
             raised[0] == 0 and done[0] == 0 and new != old and on_one_value(aa, new) and out.get("rotated") is True and out.get("hooks") == route_names(aa)
             and f"{aa}-session" in out.get("routes", []) and json.loads(run.kit("andon", "show", bot=aa)[1])["stopped"] is True, done[1] + done[2])
    fired = len(bed.reader.fired)
    stale = (signed(aa, old), session_hit(aa, derived(old)))
    quiet = len(bed.reader.fired) == fired
    fresh = (signed(aa, new), session_hit(aa, derived(new)))
    woken = {profile for profile, _, _ in bed.reader.fired[fired:]}
    crossed = (signed(bb, new, to=bb), session_hit(bb, derived(new)))
    run.step("webhook rotate: the previous value and the session value derived from it, accepted before, are refused and wake nothing; the new ones wake only that project's route, "
             "and the other projects' values, routes and hooks are unchanged",
             before == (202, 200) and stale == (401, 404) and quiet and fresh == (202, 200) and woken == {aa} and crossed == (401, 404) and others() == untouched,
             json.dumps([before, stale, fresh, sorted(woken), crossed]))

    current = value()
    snapshot = (env_path.read_bytes(), store_path.read_bytes(), json.dumps(hooks(aa)), others())

    def unchanged() -> bool:
        return (env_path.read_bytes(), store_path.read_bytes(), json.dumps(hooks(aa)), others()) == snapshot

    foreign = rotate("--project", "bb")
    healing = command("heal")
    unnamed = rotate(bot=BOOTSTRAP)
    unknown = rotate("--project", "zz", bot=CHIEF)
    run.step("webhook rotate: a project bot names no project but its own and cannot run heal, bootstrap must name one, an unknown one is refused, and none of them changes anything",
             foreign[0] == 1 and "only the webhook secret of its own project" in foreign[2] and healing[0] == 1 and unnamed[0] == 1 and "webhooks rotate --project P" in unnamed[2]
             and unknown[0] == 1 and "no project zz" in unknown[2] and unchanged(), foreign[2] + healing[2] + unnamed[2] + unknown[2])

    down = rotate(post=lambda *_: DOWN)
    run.update_gh(lambda state: state.update(fail_reads=["hooks"]))
    unreadable = rotate()
    run.update_gh(lambda state: state.update(fail_reads=[]))
    run.step("webhook rotate: with the gateway down or the GitHub hooks unreadable nothing is changed and the refusal says which",
             down[0] == 1 and "gateway is not answering" in down[2] and unreadable[0] == 1 and "cannot be read" in unreadable[2] and unchanged(), down[2] + unreadable[2])

    held = {f"{aa}-pr": {**entries(aa)[f"{aa}-pr"], "secret": current}}
    stuck = PalReader(run.hermes, held=held)
    kept = rotate(post=stuck)
    run.step("webhook rotate: a gateway still holding a route from its start fails the gateway step, puts the previous value back and leaves GitHub untouched",
             kept[0] == 1 and "failed at step gateway routes" in kept[2] and "faker-kit gateway restart" in kept[2] and "back on its previous value" in kept[2]
             and on_one_value(aa, current) and signed(aa, current) == 202 and others() == untouched, kept[2])

    second = str(hooks(aa)[1]["id"])
    rules(**{f"h{second}": [1]})
    partial = rotate()
    run.step("webhook rotate: a failure at the second GitHub hook puts the gateway and the first hook back, so one value works end to end, and names the step",
             partial[0] == 1 and f"failed at step GitHub hook {aa}-issues (GitHub answered HTTP 422)" in partial[2] and "back on its previous value" in partial[2] and on_one_value(aa, current)
             and signed(aa, current) == 202 and others() == untouched, partial[2])
    again = rotate()
    run.step("webhook rotate: running it again after that failure finishes the rotation", again[0] == 0 and value() != current and on_one_value(aa, value())
             and signed(aa, current) == 401, again[1] + again[2])

    current = value()
    first = str(hooks(aa)[0]["id"])
    rules(**{f"h{first}": [2], f"h{second}": [1, 2]})
    broken = rotate()
    rules()
    healed = rotate()
    run.step("webhook rotate: when putting a hook back fails too, the refusal names it and says to run again, and the next run sets every part to one value",
             broken[0] == 1 and "also failed at: GitHub hook aa-bot-pr" in broken[2] and "Run the same command again" in broken[2] and healed[0] == 0 and on_one_value(aa, value())
             and signed(aa, current) == 401, broken[2] + healed[2])

    current, good = value(), store_path.read_text()
    store_path.write_text("[")
    corrupt = rotate()
    store_path.write_text(good)
    run.step("webhook rotate: an unwritable gateway route file fails the gateway step and the saved value stays as it was",
             corrupt[0] == 1 and "failed at step gateway routes" in corrupt[2] and on_one_value(aa, current), corrupt[2])

    held_b = value(bb)
    by_chief = rotate("--project", "bb", bot=CHIEF)
    after_chief = value(bb)
    by_bootstrap = rotate("--project", "bb", bot=BOOTSTRAP)
    run.step("webhook rotate: the chief and the bootstrap bot rotate a project they name",
             by_chief[0] == 0 and by_bootstrap[0] == 0 and held_b != after_chief != value(bb) and on_one_value(bb, value(bb)) and value() == current, by_chief[2] + by_bootstrap[2])

    for line in (run.bin / "patched.jsonl").read_text().splitlines():
        found = json.loads(line)["config"]["secret"]
        values.update((found, derived(found)))
    captured = "".join([*outputs, run.gh_log.read_text(), *(p.read_text(errors="replace") for p in run.team.rglob("*") if p.is_file() and p.suffix in (".json", ".log"))])
    leaked = [v[:4] for v in values if v in captured]
    run.step("webhook rotate: no stored or derived value of any rotation appears in stdout, stderr, errors echoing the request, gh argv, or the kit's own files",
             len(values) >= 16 and not leaked, f"{len(values)} values, {len(outputs)} outputs, {len(leaked)} leaked")


class Receiver(http.server.BaseHTTPRequestHandler):
    heard: ClassVar[list[tuple[str, str]]] = []

    def do_POST(self) -> None:
        self.heard.append((self.headers.get("X-Gitlab-Token", ""), self.rfile.read(int(self.headers["Content-Length"])).decode()))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_: object) -> None:
        return


def typed_link(run: Run) -> tuple[int, str]:
    screen, terminal = pty.openpty()
    done = subprocess.Popen([sys.executable, str(KIT_BIN), "webhooks", "link"], env={**os.environ, **run.env()}, stdin=subprocess.DEVNULL, stdout=terminal, stderr=terminal)
    os.close(terminal)
    seen = b""
    with contextlib.suppress(OSError):
        while part := os.read(screen, 4096):
            seen += part
    os.close(screen)
    return done.wait(), seen.decode()


def link_steps(run: Run, project: Callable[..., tuple[int, str, str]], brief: Callable[[str, str], str], clean: Callable[..., bool], hook_value: str) -> None:
    by_bot = project("webhooks", "link")
    by_chief = run.kit("webhooks", "link", bot=CHIEF)
    script = run.kit("webhooks", "link", bot=None)
    typed, printed = typed_link(run)
    run.step("webhook link: only the owner's shell may link a Mac, and the secrets go to a pipe, never to a terminal",
             by_bot[0] == by_chief[0] == 1 and "own shell" in by_bot[2] + by_chief[2] and clean(by_bot[1] + by_bot[2] + by_chief[1] + by_chief[2]) and script[0] == 0
             and typed == 1 and "only writes to a pipe" in printed and clean(printed + script[2] + (run.team / "session-link.json").read_text()), by_bot[2] + by_chief[2] + script[2] + printed)
    mac = run.root / "mac"
    folder = mac / ".config" / "faker-kit"
    folder.mkdir(parents=True)
    (folder / "session-gone-bot.curl").write_text("old")
    installed = [subprocess.run(["sh"], input=script[1], env={"HOME": str(mac), "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, check=False) for _ in range(2)]
    linked = folder / f"session-{BOT}.curl"
    run.step("webhook link: the script leaves one private file per project bot on the Mac, drops the file of a bot that is gone, and prints no secret",
             all(done.returncode == 0 and clean(done.stdout + done.stderr) for done in installed) and [p.name for p in folder.iterdir()] == [linked.name]
             and stat.S_IMODE(linked.stat().st_mode) == 0o600 and stat.S_IMODE(folder.stat().st_mode) == 0o700 and derived(hook_value) in linked.read_text(), installed[1].stdout + installed[1].stderr)

    shown_prompt = project("launch", "--brief-file", brief("on-mac-linked", "yes simulator"), "--show-prompt")
    launched = project("launch", "--brief-file", brief("on-mac-linked", "yes simulator"))
    reprinted = project("launch", "--brief-file", brief("on-mac-linked", "yes simulator"))
    call = json.loads(launched[1])
    message = call["call"]["args"]["message"]
    command = re.search(r"run this to say where you are, and never print or commit its token: `([^`]+)`", message)
    run.step("webhook link: a T3 launch then carries a status command that names the Mac's private file, with no address and no token, and a reprint is the same message",
             command is not None and call["reports"] == "on" and f'curl -K "$HOME/.config/faker-kit/session-{BOT}.curl"' in command[1] and "<key>" in shown_prompt[1]
             and BASE not in message and clean("".join((*shown_prompt, *launched, *reprinted)[1::3])) and json.loads(reprinted[1])["call"] == call["call"], launched[2] + message[-400:])

    assert project("loop", "unit", "linked-review", "--title", "Visitors see a reviewed change", "--review")[0] == 0
    reviewed = project("launch", "--brief-file", str(run.brief("linked-review.md", "Review it.\nDELIVERABLE: review\n", decided=False, routed=False)))
    asked = json.loads(reviewed[1]) if reviewed[0] == 0 else {}
    run.step("webhook link: a read-only review on a linked Mac carries no status command and names no report channel, since its plan-mode thread runs no command",
             "reports" not in asked and "Status rule" not in asked.get("call", {}).get("args", {}).get("message", "Status rule"), reviewed[2] or reviewed[1][-400:])

    server = http.server.HTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    linked.write_text(linked.read_text().replace(address(BOT, f"{BOT}-session"), f"http://127.0.0.1:{server.server_port}/"))
    ran = subprocess.run(["sh", "-c", (command[1] if command else "false").replace("STATE", "blocked").replace("ONE LINE", "needs the store login")],
                         env={"HOME": str(mac), "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, check=False)
    server.shutdown()
    sent_token, body = Receiver.heard[-1] if Receiver.heard else ("", "")
    fields = dict(parse_qsl(body))
    taken = project("session", "report", stdin=json.dumps(fields).encode())
    run.step("webhook link: that command, run as printed in the Mac's shell, sends the project's token and a report the kit takes, which wakes the bot with what the session said",
             ran.returncode == 0 and sent_token == derived(hook_value) and taken[0] == 0 and json.loads(taken[1]) == {
                 "state": "blocked", "wake": True, "duplicate": False, "unit": "on-mac-linked", "note": json.loads(taken[1])["note"]} and "needs the store login" in taken[1],
             ran.stderr + taken[1] + taken[2])


def launch_steps(run: Run) -> None:
    hook_value = "rotate-e2e-launch-value"
    token = derived(hook_value)
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    (run.team / "machine.yaml").write_text(machine_yaml(bots={BOT: (PROJECT, "acme/shop")}))
    with (run.hermes / ".env").open("a") as env_file:
        env_file.write(f"{env_key(BOT)}={hook_value}\n")
    run.update_gh(lambda state: state.update(pulls=[]))
    board = Board(run)
    ledger(run)
    outputs: list[str] = []

    def project(*argv: str, stdin: bytes | None = None, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        done = run.kit(*argv, bot=BOT, tool=cron, stdin=stdin, env=env)
        outputs.append(done[1] + done[2])
        return done

    def brief(unit: str, mac: str) -> str:
        return str(run.brief(f"{unit}.md", f"/faker-mode\n\nGOAL: {unit}.\nNEEDS-MAC-TEST: {mac}\n"))

    assert run.kit("pickup", "off", bot=CHIEF, tool=cron)[0] == 0
    assert run.kit("loop", "migrate", "--apply", bot=CHIEF)[0] == 0
    assert project("loop", "migrate", "--apply")[0] == 0
    for unit in ("on-mac", "on-mac-linked", "on-mac-rotated", "on-cloud", "cloud-fails", "after-rotation"):
        assert project("loop", "unit", unit, "--title", f"Visitors see {unit}")[0] == 0
    dispatch(run, T3_GOOD)

    def clean(text: str, keys: tuple[str, ...] = ()) -> bool:
        return not any(secret in text for secret in (hook_value, token, *keys))

    shown = project("launch", "--brief-file", brief("on-mac", "yes simulator"), "--show-prompt")
    launched = project("launch", "--brief-file", brief("on-mac", "yes simulator"))
    reprinted = project("launch", "--brief-file", brief("on-mac", "yes simulator"))
    message = json.loads(launched[1])["call"]["args"]["message"] if launched[0] == 0 else ""
    records = "".join(p.read_text() for p in (run.team / "launches" / BOT).glob("*.json"))
    for path in (run.team / "launches" / BOT).glob("*.json"):
        path.write_text(json.dumps({**json.loads(path.read_text()), "used": True}))
    refused = project("launch", "--brief-file", brief("on-mac", "yes simulator"))
    card = board.by_key()[f"faker-kit:{PROJECT}:on-mac"]["body"]
    run.step("webhook rotate: before the owner links a Mac, a T3 launch call, its preview, its reprint, its failure and its prepared record carry no status command or session value, "
             "and no report is expected",
             shown[0] == 0 and launched[0] == 0 and reprinted[0] == 0 and refused[0] == 1 and message and "Closing summary rule" in message and json.loads(launched[1])["reports"].startswith("off")
             and not any(word in shown[1] + message for word in ("Status rule", "X-Gitlab-Token", "-session'")) and "Launch-nonce" not in card
             and not (run.team / "reports" / BOT / "on-mac.json").exists() and clean("".join(outputs) + records + card), launched[2] + refused[2] + message[-200:])

    link_steps(run, project, brief, clean, hook_value)

    preview = project("launch", "--brief-file", brief("on-cloud", "no unit tests only"), "--show-prompt")
    cloud = project("launch", "--brief-file", brief("on-cloud", "no unit tests only"))

    def status_of_last_session() -> tuple[str, str, str]:
        found = [match for line in run.claude_log.read_text().splitlines() if (match := STATUS.search(json.loads(line).get("argv", [""])[-1]))]
        return found[-1].groups() if found else ("-", "-", "-")

    sent_token, nonce, key = status_of_last_session()
    echo = run.root / "claude-echo"
    echo.write_text(f"#!{sys.executable}\nimport sys\nif sys.argv[1:] == ['--version']: sys.exit(print('2.0.0 (Claude Code)'))\n"
                    "if sys.argv[1] == 'auth': sys.exit(print('{\"loggedIn\": true}'))\nprint(next(line for line in sys.argv[-1].splitlines() if 'X-Gitlab-Token' in line))\nsys.exit(1)\n")
    echo.chmod(0o755)
    failing = project("launch", "--brief-file", brief("cloud-fails", "no unit tests only"), env={"FAKER_KIT_CLAUDE_BIN": str(echo)})
    logs = "".join(p.read_text(errors="replace") for p in run.home.rglob("launch-*.log"))
    run.step("webhook rotate: a cloud session still gets its status command, while its launch output, --show-prompt, failure and launch logs hold no session value",
             cloud[0] == 0 and preview[0] == 0 and sent_token == token and "<token>" in preview[1] and failing[0] == 1 and "[redacted status credential]" in logs
             and clean("".join(outputs) + logs, (key, nonce)), cloud[2] + failing[2][:200])

    def report(unit: str, launch: str, report_key: str) -> int:
        payload = {"unit": unit, "launch": launch, "key": report_key, "state": "working", "note": ""}
        return project("session", "report", stdin=json.dumps(payload).encode())[0]

    gateway = PalReader(run.hermes)

    def hit(session_token: str) -> int:
        return int(gateway(address(BOT, f"{BOT}-session"), {"X-Gitlab-Token": session_token}, b"{}"))

    accepted_before = report("on-cloud", nonce, key)
    rotated = run.kit("webhooks", "rotate", bot=BOT, post=gateway)
    outputs.append(rotated[1] + rotated[2])
    old_session = (report("on-cloud", nonce, key), hit(token))
    unlinked = project("launch", "--brief-file", brief("on-mac-rotated", "yes simulator"))
    run.step("webhook rotate: after a rotation a T3 launch asks for no report until the owner links the Mac again, and the rotation says so",
             unlinked[0] == 0 and "Status rule" not in json.loads(unlinked[1])["call"]["args"]["message"] and json.loads(unlinked[1])["reports"].startswith("off")
             and "faker-kit webhooks link" in json.loads(rotated[1])["notice"], unlinked[2] + rotated[1][-300:])
    relaunched = project("launch", "--brief-file", brief("after-rotation", "no unit tests only"))
    new_token, new_nonce, new_key = status_of_last_session()
    new_session = (report("after-rotation", new_nonce, new_key), hit(new_token))
    run.step("webhook rotate: a session report and session token from a launch before the rotation are refused, and those of a launch after it are accepted",
             accepted_before == 0 and rotated[0] == 0 and old_session == (1, 404) and relaunched[0] == 0 and new_token != token and new_session == (0, 200)
             and clean("".join(outputs), (key, new_key, new_token)), json.dumps([accepted_before, old_session, new_session]) + rotated[2])

    for unit, kind in (("ops-on-mac", "yes"), ("mock-on-mac", "mockup")):
        fields = {"Backend": "t3code", "Ops": kind, "Outcome": "verified", "Thread": f"thread-{unit}", "Run": "7 session t3code launch", "Launch-at": str(run.clock - 600)}
        board.add_card(f"faker-kit:{PROJECT}:{unit}", unit, card_body(unit, "Check the machine", None, run.clock - 700, fields=fields), BOT, "running")
    closed = []
    for unit, said in (("ops-on-mac", "read the logs, nothing failed"), ("mock-on-mac", "```html\n<p>mock</p>\n```\nOne paragraph.")):
        thread = project("loop", "thread", unit, "--state", "completed")
        close = project("loop", "close", unit, "--as", "verified", "--evidence", "-", stdin=said.encode())
        closed.append((thread[0], close[0], close[1][:120] + close[2][:200]))
    follow = run.team / "briefs" / BOT / "follow.md"
    follow.write_text("Also cover the empty state.")
    board.add_card(f"faker-kit:{PROJECT}:talk-on-mac", "talk-on-mac", card_body("talk-on-mac", "Talk", None, run.clock - 700, fields={"Backend": "t3code", "Thread": "thread-9"}), BOT, "running")
    followed = project("session", "followup", "talk-on-mac", "--text-file", str(follow))
    words = json.loads(followed[1])["call"]["args"]["message"] if followed[0] == 0 else ""
    run.step("webhook rotate: T3 ops and mockup units with no session report still close by thread state and loop close, and a T3 follow-up asks for no status command",
             [row[:2] for row in closed] == [(0, 0), (0, 0)] and "Closing summary:" in words and "status command" not in words, json.dumps(closed)[:300] + followed[2] + words[-200:])
