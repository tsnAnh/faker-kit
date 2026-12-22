from __future__ import annotations

import hashlib
import hmac
import json
import re
import sys
from typing import TYPE_CHECKING

from faker_kit_env import set_env
from faker_kit_machine import route_url, routes, secret_env, session_report_key, session_route_name, session_secret
from faker_kit_reports import SessionReports
from kanban_scenario import BOT, CHIEF, PROJECT, Board, ledger
from pickup_scenario import card_body, cron
from t3code_scenario import GOOD as T3_GOOD
from t3code_scenario import dispatch
from webhook_heal_scenario import BASE, BOOTSTRAP, DOWN, Bed, machine_yaml
from webhook_hot_load_scenario import PalReader, read_env

if TYPE_CHECKING:
    from run_dispatch_e2e import Ctx, Run

SUBSCRIPTIONS = "webhook_subscriptions.json"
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
        found = read_env(run.hermes)[secret_env(bot)]
        values.update((found, session_secret(found)))
        return found

    def rules(**failing: list[int]) -> None:
        (run.bin / "rules.json").write_text(json.dumps({key.removeprefix("h"): at for key, at in failing.items()}))
        (run.bin / "seen.json").unlink(missing_ok=True)

    def command(*argv: str, bot: str | None = aa, post: object = None) -> tuple[int, str, str]:
        done = run.kit("webhooks", *argv, bot=bot, post=post or bed.net)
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
        session = stored.pop(session_route_name(bot))
        return (value(bot) == expected and session["secret"] == session_secret(expected) and {e["secret"] for e in stored.values()} == {expected}
                and sorted(stored) == sorted(routes(bot)) and {h["config"]["secret"] for h in hooks(bot)} == {expected})

    def signed(bot: str, secret: str, event: str = "pull_request", to: str | None = None) -> int:
        name = f"{to or bot}-pr"
        body = json.dumps({"repository": {"full_name": bed.bots[bot][1]}, "action": "opened"}).encode()
        headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": hashlib.sha256(f"{bot}{name}{secret}{len(bed.reader.hits)}".encode()).hexdigest(),
                   "X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}
        return int(bed.reader(route_url(BASE, to or bot, name), headers, body))

    def session_hit(bot: str, token: str) -> int:
        return int(bed.reader(route_url(BASE, bot, session_route_name(bot)), {"X-Gitlab-Token": token}, b"{}"))

    def report(secret: str, unit: str = "u-aa") -> tuple[int, str, str]:
        nonce = "0123456789abcdef"
        payload = {"unit": unit, "launch": nonce, "key": session_report_key(secret, "aa", unit, nonce), "state": "working", "note": ""}
        SessionReports(run.team, aa, lambda: run.clock).launch(unit, nonce)
        done = run.kit("session", "report", bot=aa, stdin=json.dumps(payload).encode())
        outputs.append(done[1] + done[2])
        return done

    def others() -> str:
        return json.dumps([[value(bot), entries(bot), hooks(bot)] for bot in (bb, "cc-bot")], sort_keys=True)

    old = value()
    untouched = others()
    before = (signed(aa, old), report(old)[0], session_hit(aa, session_secret(old)))
    raised = run.kit("andon", "raise", "a", "value", "leaked", bot=aa)
    done = rotate()
    out = json.loads(done[1]) if done[0] == 0 else {}
    new = value()
    run.step("webhook rotate: a project bot's one command renews the stored value, every gateway route with the session route, and both GitHub hooks, while its andon cord stays up",
             raised[0] == 0 and done[0] == 0 and new != old and on_one_value(aa, new) and out.get("rotated") is True and out.get("hooks") == list(routes(aa))
             and session_route_name(aa) in out.get("routes", []) and json.loads(run.kit("andon", "show", bot=aa)[1])["stopped"] is True, done[1] + done[2])
    fired = len(bed.reader.fired)
    stale = (signed(aa, old), session_hit(aa, session_secret(old)), report(old)[0])
    quiet = len(bed.reader.fired) == fired
    fresh = (signed(aa, new), session_hit(aa, session_secret(new)), report(new)[0])
    woken = {profile for profile, _, _ in bed.reader.fired[fired:]}
    crossed = (signed(bb, new, to=bb), session_hit(bb, session_secret(new)))
    run.step("webhook rotate: the previous value and the session value derived from it, accepted before, are refused and wake nothing; the new ones wake only that project's route, "
             "and the other projects' values, routes and hooks are unchanged",
             before == (202, 0, 200) and stale == (401, 404, 1) and quiet and fresh == (202, 200, 0) and woken == {aa} and crossed == (401, 404) and others() == untouched,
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

    held = {f"{aa}-pr": {**routes(aa)[f"{aa}-pr"], "secret": current}}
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
        values.update((found, session_secret(found)))
    captured = "".join([*outputs, run.gh_log.read_text(), *(p.read_text(errors="replace") for p in run.team.rglob("*") if p.is_file() and p.suffix in (".json", ".log"))])
    leaked = [v[:4] for v in values if v in captured]
    run.step("webhook rotate: no stored or derived value of any rotation appears in stdout, stderr, errors echoing the request, gh argv, or the kit's own files",
             len(values) >= 16 and not leaked, f"{len(values)} values, {len(outputs)} outputs, {len(leaked)} leaked")


def launch_steps(run: Run) -> None:
    hook_value = "rotate-e2e-launch-value"
    token = session_secret(hook_value)
    bots = run.team / "bots.yaml"
    bots.write_text(bots.read_text().replace("bots:\n", f"bots:\n  {CHIEF}:\n    role: chief\n", 1))
    (run.hermes / "profiles" / CHIEF).mkdir(parents=True, exist_ok=True)
    (run.team / "machine.yaml").write_text(machine_yaml(bots={BOT: (PROJECT, "acme/shop")}))
    set_env(run.hermes, secret_env(BOT), hook_value)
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
    for unit in ("on-mac", "on-cloud", "cloud-fails"):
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
    run.step("webhook rotate: a T3 launch call, its preview, its reprint, its failure and its prepared record carry no status command or session value, and no report is expected",
             shown[0] == 0 and launched[0] == 0 and reprinted[0] == 0 and refused[0] == 1 and message and "Closing summary rule" in message
             and not any(word in shown[1] + message for word in ("Status rule", "X-Gitlab-Token", "-session'")) and "Launch-nonce" not in card
             and not SessionReports(run.team, BOT, lambda: run.clock).path("on-mac").exists() and clean("".join(outputs) + records + card), launched[2] + refused[2] + message[-200:])

    preview = project("launch", "--brief-file", brief("on-cloud", "no unit tests only"), "--show-prompt")
    cloud = project("launch", "--brief-file", brief("on-cloud", "no unit tests only"))
    sent = next((json.loads(line)["argv"][-1] for line in reversed(run.claude_log.read_text().splitlines()) if "Status rule" in line), "")
    nonce, key = re.search(r"launch=([0-9a-f]{16})&key=([0-9a-f]{32})", sent).groups() if "launch=" in sent else ("-", "-")
    echo = run.root / "claude-echo"
    echo.write_text(f"#!{sys.executable}\nimport sys\nif sys.argv[1:] == ['--version']: sys.exit(print('2.0.0 (Claude Code)'))\n"
                    "if sys.argv[1] == 'auth': sys.exit(print('{\"loggedIn\": true}'))\nprint(next(line for line in sys.argv[-1].splitlines() if 'X-Gitlab-Token' in line))\nsys.exit(1)\n")
    echo.chmod(0o755)
    failing = project("launch", "--brief-file", brief("cloud-fails", "no unit tests only"), env={"FAKER_KIT_CLAUDE_BIN": str(echo)})
    logs = "".join(p.read_text(errors="replace") for p in run.home.rglob("launch-*.log"))
    run.step("webhook rotate: a cloud session still gets its status command, while its launch output, --show-prompt, failure and launch logs hold no session value",
             cloud[0] == 0 and preview[0] == 0 and token in sent and "<token>" in preview[1] and failing[0] == 1 and "[redacted status credential]" in logs
             and clean("".join(outputs) + logs, (key, nonce)), cloud[2] + failing[2][:200])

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
