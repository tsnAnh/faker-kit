from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import dispatch_skill
from kanban_scenario import BOT, CHIEF, PROJECT, Board, json_of
from t3code_scenario import GOOD, claude_calls, dispatch, remove_dispatch

if TYPE_CHECKING:
    from run_dispatch_e2e import Run

PNG = b"\x89PNG\r\n\x1a\n" + b"owner reference screenshot"
JPEG = b"\xff\xd8\xff\xe0" + b"second reference"
FIRST = "auth-screen.png"
DATA = {FIRST: PNG, "auth-screen-2.png": PNG + b"!", "second.jpg": JPEG}
ARGS = {"title", "workspaceStrategy", "modelSelection", "message", "projectId"}
LAUNCH_TOOL = "mcp__t3code__t3_thread_launch"
ATTACH_TOOL = "mcp__t3code__t3_thread_send_attachments"
FOLDER = ".faker-kit-refs"


def attach_refs_steps(run: Run, board: Board) -> None:
    shots = run.root / "shots"
    (shots / "other").mkdir(parents=True)
    files = {"first": shots / FIRST, "dup": shots / "other" / FIRST, "jpeg": shots / "second.jpg", "notes": shots / "notes.txt", "fake": shots / "fake.png",
             "big": shots / "big.png", "link": shots / "link.png"}
    files["first"].write_bytes(PNG)
    files["dup"].write_bytes(PNG + b"!")
    files["jpeg"].write_bytes(JPEG)
    files["notes"].write_text("not an image")
    files["fake"].write_text("this is text named png")
    files["big"].write_bytes(PNG + b"\0" * (10 * 1024 * 1024))
    files["link"].symlink_to(files["first"])
    store = run.team / "attachments"
    origin = run.root / "origin"

    def parts() -> int:
        return len(board.state()["creates"])

    def handoff(*attach: Path, part: str = "Match the owner's reference screens") -> tuple[int, str, str]:
        flags = [arg for path in attach for arg in ("--attach", str(path))]
        return run.kit("handoff", "--project", PROJECT, "--part", part, "--decisions", "none: the owner's screens decide", "--title", "Screens match the references", *flags, bot=CHIEF)

    def git(*argv: str) -> str:
        return subprocess.run(["git", "-C", str(origin), "-c", "user.email=f@k.e", "-c", "user.name=fake", *argv], check=True, capture_output=True, text=True).stdout

    def brief(unit: str, extra: str = "") -> Path:
        return run.brief(f"{unit}.md", f"/faker-mode\n\nGOAL: {unit}.\n{extra}")

    def calls() -> list[dict]:
        return [json.loads(line) for line in run.claude_log.read_text().splitlines()]

    def card_field(unit: str, name: str) -> str:
        body = board.by_key()[f"faker-kit:{PROJECT}:{unit}"]["body"]
        return next((line.partition(": ")[2] for line in body.splitlines() if line.startswith(f"{name}: ")), "")

    before = parts()
    refused = {name: handoff(files[name]) for name in ("notes", "fake", "big", "link")}
    refused["missing"] = handoff(shots / "gone.png")
    run.step("attach refs: handoff --attach refuses a file that is not png, jpg, jpeg, webp, gif or pdf, one whose bytes are not that kind, one over 10 MB, a link and a missing file with one "
             "sentence each, and hands out no part and copies nothing",
             all(code != 0 for code, _, _ in refused.values()) and parts() == before and not any(store.glob("*")) and "not one of them" in refused["notes"][2]
             and "not a real png file" in refused["fake"][2] and "over the 10 MB limit" in refused["big"][2] and "not a link" in refused["link"][2],
             " | ".join(f"{name}: {err.strip()[:70]}" for name, (_, _, err) in refused.items()))

    made = handoff(files["first"], files["dup"], files["jpeg"])
    out = json_of(made)
    ref, kept = out.get("ref", ""), out.get("attachments", [])
    folder = store / ref
    names = [item["name"] for item in kept]
    run.step("attach refs: handoff --attach copies each file into attachments/<REF>/ under its own name (a repeated name gets a numeric suffix), prints name, bytes and store path for each, and "
             "leaves no staging folder",
             made[0] == 0 and sorted(names) == sorted(DATA) and all(item["bytes"] == len(DATA[item["name"]]) for item in kept)
             and all(item["path"] == str(folder / item["name"]) and Path(item["path"]).read_bytes() == DATA[item["name"]] for item in kept)
             and sorted(path.name for path in store.iterdir()) == [ref] and "attachments_note" in out,
             json.dumps(kept))
    plain = json_of(handoff(part="A part with no reference images"))
    run.step("attach refs: a handoff with no --attach prints no attachments and creates no folder",
             "attachments" not in plain and not (store / plain.get("ref", "x")).exists(), json.dumps(sorted(plain)))

    def unit(name: str) -> tuple[int, str, str]:
        return run.kit("loop", "unit", name, "--part", str(out["id"]), "--title", f"Screens match for {name}", bot=BOT)

    assert unit("refs-cloud")[0] == 0
    seen = claude_calls(run)
    code, shown, err = run.kit("launch", "--check", "--show-prompt", "--brief-file", str(brief("refs-cloud")), bot=BOT)
    preview = json.loads(shown) if code == 0 else {}
    wanted = [f"{FOLDER}/refs-cloud/{name}" for name in names]
    run.step("attach refs: launch --check --show-prompt lists the unit's attachments, adds one reference-images part to the prompt with their checkout paths, the view rule and the delete rule, "
             "and starts and writes nothing",
             code == 0 and [item["name"] for item in preview.get("attachments", [])] == names and all(path in preview["prompt"] for path in wanted)
             and "View these reference images before starting" in preview["prompt"] and f"Delete `{FOLDER}/` in your last commit so the pull request never carries them" in preview["prompt"]
             and [c["name"] for c in preview["components"]][-1] == "reference images" and preview["prompt"].count("Reference images:") == 1 and claude_calls(run) == seen,
             err.strip() or preview.get("prompt", "")[-300:])

    started = run.kit("launch", "--brief-file", str(brief("refs-cloud")), bot=BOT, env={"E2E_CLAUDE_UNIQUE": "1"})
    call = calls()[-1] if claude_calls(run) == seen + 1 else {"argv": ["", ""], "cwd": ""}
    workdir = Path(call.get("cwd", "/nonexistent"))
    branches = git("branch", "--list", "faker-kit-refs/refs-cloud-*").split()
    pushed = git("ls-tree", "-r", "--name-only", branches[-1]).split() if branches else []
    run.step("attach refs: a cloud launch commits the unit's attachments under .faker-kit-refs/<unit>/ on a branch of its own that starts at the default branch, pushes it, and starts the session "
             "from that checkout with the prompt naming the paths; the default branch and the shared checkout carry none",
             started[0] == 0 and workdir.name.startswith("launch-") and all((workdir / path).read_bytes() == DATA[name] for path, name in zip(wanted, names, strict=True))
             and sorted(path for path in pushed if path.startswith(FOLDER)) == sorted(wanted) and len(branches) == 1 and FOLDER not in git("ls-tree", "-r", "--name-only", "main")
             and not (workdir.parent / "repo" / FOLDER).exists() and all(path in call["argv"][1] for path in wanted) and "Reference images:" in call["argv"][1]
             and git("log", "--format=%s", "-1", branches[0]).strip() == "chore: reference images for refs-cloud" and card_field("refs-cloud", "Session").startswith("https://claude.ai/code/"),
             started[2].strip() or json.dumps(pushed))

    assert unit("refs-tracked")[0] == 0
    (origin / FOLDER).mkdir()
    (origin / FOLDER / "keep.txt").write_text("tracked")
    git("add", FOLDER)
    git("commit", "-q", "-m", "track the refs folder")
    seen = claude_calls(run)
    tracked = run.kit("launch", "--brief-file", str(brief("refs-tracked")), bot=BOT)
    status = board.by_key()[f"faker-kit:{PROJECT}:refs-tracked"]["status"]
    git("rm", "-q", "-r", FOLDER)
    git("commit", "-q", "-m", "untrack the refs folder")
    run.step("attach refs: a cloud launch with attachments for a repository that already tracks .faker-kit-refs/ is refused naming the folder, starts no session and leaves the card ready",
             tracked[0] != 0 and f"already tracks {FOLDER}/" in tracked[2] and claude_calls(run) == seen and status == "ready", tracked[2].strip())

    plain_part = json_of(run.kit("handoff", "--project", PROJECT, "--part", "A part with no pictures", "--decisions", "none: obvious", "--title", "Nothing to attach", bot=CHIEF))
    assert run.kit("loop", "unit", "refs-none", "--part", str(plain_part["id"]), "--title", "No pictures here", bot=BOT)[0] == 0
    code, shown, _ = run.kit("launch", "--check", "--show-prompt", "--brief-file", str(brief("refs-none")), bot=BOT)
    quiet = json.loads(shown) if code == 0 else {}
    seen = claude_calls(run)
    plain_start = run.kit("launch", "--brief-file", str(brief("refs-none")), bot=BOT, env={"E2E_CLAUDE_UNIQUE": "1"})
    sent = calls()[-1] if claude_calls(run) == seen + 1 else {"argv": [""], "cwd": ""}
    run.step("attach refs: a launch of a unit whose part holds no attachments is unchanged: no reference-images part, no mention in the "
             "prompt, no refs branch, and the session starts in the shared checkout",
             plain_start[0] == 0 and "attachments" not in quiet and "reference images" not in [c["name"] for c in quiet["components"]] and "Reference images" not in sent["argv"][1]
             and FOLDER not in sent["argv"][1] and sent["cwd"].endswith("/repo") and not git("branch", "--list", "faker-kit-refs/refs-none-*").strip()
             and sent["argv"][1].startswith(quiet["prompt"].split("\nStatus rule:")[0]),
             plain_start[2].strip())

    guard = run.team / "guard.yaml"
    guard.write_text(guard.read_text().replace("max_in_flight_t3code: 4", "max_in_flight_t3code: 20"))
    dispatch(run, GOOD)
    assert unit("refs-t3")[0] == 0
    assert run.kit("loop", "unit", "refs-t3-none", "--part", str(plain_part["id"]), "--title", "No pictures for the thread", bot=BOT)[0] == 0
    t3_run = run.kit("launch", "--brief-file", str(brief("refs-t3", "NEEDS-MAC-TEST: yes e2e fixture\n")), bot=BOT)
    t3_plain_run = run.kit("launch", "--brief-file", str(brief("refs-t3-none", "NEEDS-MAC-TEST: yes e2e fixture\n")), bot=BOT)
    t3, t3_plain = json_of(t3_run), json_of(t3_plain_run)
    remove_dispatch(run)
    keys = list(t3)
    attach = t3.get("attach_images", {})
    store_paths = [str(folder / name) for name in names]
    run.step("attach refs: a T3 launch prints the attachment call right after the unchanged thread-launch call, with the store paths and the instruction to make it right after the launch, and puts "
             "the paths in the thread's first message; a T3 launch with no attachments prints none and the same call keys",
             t3.get("call", {}).get("tool") == LAUNCH_TOOL and set(t3["call"]["args"]) == ARGS == set(t3_plain["call"]["args"]) and keys.index("attach_images") == keys.index("call") + 1
             and attach.get("tool") == ATTACH_TOOL and attach["args"]["paths"] == store_paths and "right after the thread launch call" in attach["then"]
             and all(path in t3["call"]["args"]["message"] for path in store_paths) and "Delete `" not in t3["call"]["args"]["message"] and "attach_images" not in t3_plain
             and "Reference images" not in t3_plain["call"]["args"]["message"], t3_run[2].strip() + t3_plain_run[2].strip() + json.dumps(attach)[:300])

    text = dispatch_skill.all_text()
    run.step("attach refs: the dispatch skill tells the chief to copy a chat image to a temp file and pass it with --attach, and tells a bot to read the store and to run the printed attachment call",
             "--attach" in text and "temp file" in text and ATTACH_TOOL.removeprefix("mcp__t3code__") in text and f"{FOLDER}/<unit>/" in text, "")
