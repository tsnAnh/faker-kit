from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import yaml

Step = Callable[[str, bool, str], None]


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit(source: Path, path: str, text: str, message: str) -> str:
    target = source / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    git(source, "add", ".")
    git(source, "commit", "-qm", message)
    return git(source, "rev-parse", "HEAD")


def refresh_scenario(work: Path, step: Step, base_env: dict[str, str], fake_hermes: Path, make_source: Callable[[Path], tuple[Path, str]]) -> None:
    home = work / "home"
    hermes_home = home / ".hermes"
    state = hermes_home / "faker-kit"
    source, first = make_source(work)
    git(source, "branch", "-M", "main")
    tools = work / "tools"
    tools.mkdir()
    shutil.copy2(fake_hermes, tools / "hermes")
    env = {**base_env, "HOME": str(home), "FAKER_KIT_HOME": str(state), "PATH": f"{tools}:{base_env['PATH']}"}
    env.pop("HERMES_HOME", None)
    calls = hermes_home / "hermes-calls.log"
    wrapper = hermes_home / "bin" / "faker-kit"

    def install(ref: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(source / "hermes" / "install.sh"), "--ref", ref, "--source", str(source), "--no-gateway"],
                              env=env, capture_output=True, text=True, timeout=300)

    def refresh(extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(wrapper), "refresh"], env={**env, **(extra_env or {})}, capture_output=True, text=True, timeout=600)

    def installed() -> str:
        return (state / "installed-ref").read_text().strip()

    def head() -> str:
        return git(state / "kit", "rev-parse", "HEAD")

    def hermes_calls() -> int:
        return len(calls.read_text().splitlines()) if calls.exists() else 0

    done = install(first)
    step("install.sh records the kit source and the installed commit, and registers the kit as a Hermes post-update step",
         done.returncode == 0 and (state / "kit-source").read_text().strip() == str(source) and installed() == first
         and yaml.safe_load((hermes_home / "config.yaml").read_text())["updates"]["post_update_steps"]["faker-kit"] == {"command": [str(wrapper), "refresh"], "timeout": 1800},
         (done.stdout + done.stderr).strip()[-300:])

    before = hermes_calls()
    again = refresh()
    step("refresh on the commit already installed says so, runs no install, and touches no Hermes profile",
         again.returncode == 0 and again.stdout.strip() == f"kit already current at {first[:12]}" and installed() == first and hermes_calls() == before,
         (again.stdout + again.stderr).strip())

    second = commit(source, "hermes/templates/refresh-marker", "second\n", "second kit commit")
    before = hermes_calls()
    moved = refresh()
    new_calls = calls.read_text().splitlines()[before:]
    step("refresh installs the source's newest main with --no-gateway and prints one line naming both commits",
         moved.returncode == 0 and moved.stdout.strip() == f"kit moved {first[:12]} -> {second[:12]}" and installed() == second and head() == second
         and (state / "kit" / "hermes" / "templates" / "refresh-marker").read_text() == "second\n" and not any('"gateway"' in line for line in new_calls)
         and not list(state.glob(".refresh-*")),
         (moved.stdout + moved.stderr).strip())

    before = hermes_calls()
    repeat = refresh()
    step("a second refresh is a no-op: the same line as already current, no Hermes call, same recorded commit",
         repeat.returncode == 0 and repeat.stdout.strip() == f"kit already current at {second[:12]}" and installed() == second and hermes_calls() == before,
         (repeat.stdout + repeat.stderr).strip())

    hidden = work / "source-away"
    source.rename(hidden)
    unreachable = refresh()
    source_missing = unreachable.returncode == 1 and "kit source" in unreachable.stderr and installed() == second
    hidden.rename(source)
    step("a source that cannot be read refuses with that cause, exits 1, and leaves the installed kit alone",
         source_missing and head() == second, (unreachable.stdout + unreachable.stderr).strip())

    git(source, "rm", "-q", "hermes/bin/faker_kit.py")
    git(source, "commit", "-qm", "drop the command")
    headless = refresh()
    step("a kit commit without the command is refused before the installed kit moves",
         headless.returncode == 1 and "has no hermes/bin/faker_kit.py" in headless.stderr and installed() == second and head() == second
         and (state / "kit" / "hermes" / "bin" / "faker_kit.py").is_file() and not list(state.glob(".refresh-*")),
         (headless.stdout + headless.stderr).strip())

    git(source, "checkout", second, "--", "hermes/bin/faker_kit.py")
    profiles = source / "hermes" / "lib" / "faker_kit_profiles.py"
    fixed = commit(source, "hermes/lib/faker_kit_profiles.py", profiles.read_text().replace("UPDATE_STEP_SECONDS = 1800", "UPDATE_STEP_SECONDS = 1801"), "third kit commit")
    failed = refresh({"E2E_HERMES_CONFIG_FAIL": "1"})
    retried = refresh({"E2E_HERMES_CONFIG_FAIL": "1"})
    step("an install that fails midway refuses with its last line, never claims the kit current, and tries again on the next refresh",
         failed.returncode == 1 and "config set failed" in failed.stderr and installed() == second and head() == second
         and retried.returncode == 1 and "config set failed" in retried.stderr and not list(state.glob(".refresh-*")),
         (failed.stdout + failed.stderr).strip())

    recovered = refresh()
    step("the next refresh after the cause is fixed reports the move from the last commit that fully installed",
         recovered.returncode == 0 and recovered.stdout.strip() == f"kit moved {second[:12]} -> {fixed[:12]}" and installed() == fixed and head() == fixed
         and yaml.safe_load((hermes_home / "config.yaml").read_text())["updates"]["post_update_steps"]["faker-kit"]["timeout"] == 1801,
         (recovered.stdout + recovered.stderr).strip())

    with (state / "refresh.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        newer = commit(source, "hermes/templates/refresh-marker", "fourth\n", "fourth kit commit")
        busy = refresh()
    step("a refresh that finds another one running refuses and changes nothing", busy.returncode == 1 and "already running" in busy.stderr and installed() == fixed,
         (busy.stdout + busy.stderr).strip())

    (state / "kit-source").unlink()
    unknown = refresh()
    step("a kit with no recorded source refuses and says how to record one", unknown.returncode == 1 and "no kit source is recorded" in unknown.stderr and installed() == fixed,
         (unknown.stdout + unknown.stderr).strip())
    (state / "kit-source").write_text(str(source) + "\n")

    (state / "bots.yaml").write_text(yaml.safe_dump({"version": 1, "bots": {
        "ong-xay": {"role": "bootstrap"}, "ba-truong": {"role": "chief"}, "meo-beo": {"role": "project", "project": "shop", "repo": "acme/shop"}}}))
    guarded = {}
    for bot in ("ong-xay", "ba-truong", "meo-beo"):
        profile = hermes_home / "profiles" / bot
        profile.mkdir(parents=True, exist_ok=True)
        guarded[bot] = refresh({"HERMES_HOME": str(profile)})
    step("a bootstrap bot's refresh takes the newest main, a chief's right after finds it current, and a project bot is refused as not its command",
         guarded["ong-xay"].returncode == 0 and guarded["ong-xay"].stdout.strip() == f"kit moved {fixed[:12]} -> {newer[:12]}"
         and guarded["ba-truong"].returncode == 0 and guarded["ba-truong"].stdout.strip() == f"kit already current at {newer[:12]}"
         and guarded["meo-beo"].returncode == 1 and "meo-beo is a project bot; faker-kit refresh is not one of its commands" in guarded["meo-beo"].stderr and installed() == newer,
         json.dumps({bot: (done.returncode, (done.stdout + done.stderr).strip()) for bot, done in guarded.items()}))

    kit_dirs = [str(state / "kit" / "plugins" / name / "skills") for name in ("pstack", "trust-ladder")]
    bots_here = ["ong-xay", "ba-truong", "meo-beo"]

    def dirs_of(bot: str) -> list[str]:
        return yaml.safe_load((hermes_home / "profiles" / bot / "config.yaml").read_text()).get("skills", {}).get("external_dirs") or []

    def config_bytes() -> dict[str, bytes]:
        return {bot: (hermes_home / "profiles" / bot / "config.yaml").read_bytes() for bot in bots_here}

    keep = state / "machine.yaml"
    keep.write_text("version: 1\nbootstrap_bot: ong-xay\nskills:\n  - pstack\n  - trust-ladder\nguard:\n  trusted_authors:\n    - Codertocat\n"
                    "projects:\n  - bot: meo-beo\n    project: shop\n    repo: acme/shop\n")
    chief = {"HERMES_HOME": str(hermes_home / "profiles" / "ba-truong")}
    before_calls, current_line = hermes_calls(), f"kit already current at {newer[:12]}"
    stale_dirs = {bot: dirs_of(bot) for bot in bots_here}
    reapplied = refresh(chief)
    first_lines = reapplied.stdout.strip().splitlines()
    written = config_bytes()
    calls_after_first = hermes_calls()
    again = refresh(chief)
    step("a refresh on a current kit with a kept machine config gives every bot the kit's skill folders and reports each bot it changed, without fetching or installing a kit",
         reapplied.returncode == 0 and first_lines[0] == current_line and sorted(first_lines[1:]) == sorted(f"profile {n} brought up to date" for n in ("default", *bots_here))
         and all(not any(d in stale_dirs[bot] for d in kit_dirs) and dirs_of(bot)[-2:] == kit_dirs for bot in bots_here)
         and installed() == newer and head() == newer and not list(state.glob(".refresh-*")) and calls_after_first > before_calls,
         json.dumps({"lines": first_lines, "dirs": {bot: dirs_of(bot) for bot in bots_here}}))
    step("a second refresh changes nothing, prints only the current line, and sends Hermes no config call",
         again.returncode == 0 and again.stdout.strip() == current_line and again.stderr == "" and config_bytes() == written and hermes_calls() == calls_after_first and installed() == newer,
         (again.stdout + again.stderr).strip())
    keep.unlink()

    def refused_for_every_bot(*command: str) -> bool:
        bots = [subprocess.run([str(wrapper), *command], env={**env, "HERMES_HOME": str(hermes_home / "profiles" / bot)}, capture_output=True, text=True, timeout=120)
                for bot in guarded]
        return all(done.returncode == 1 and ("runs only from the owner's own shell, never from a bot" in done.stderr or "needs the machine owner's credential" in done.stderr) for done in bots)

    credential = state / "host-secret"
    owner_projects = subprocess.run([str(wrapper), "projects", *(["--secret-stdin"] if credential.exists() else [])], env=env, input=credential.read_text() if credential.exists() else None,
                                    capture_output=True, text=True, timeout=120)
    step("install, runner and projects stay owner-only: every bot role is refused, and the owner's own shell still runs projects",
         all(refused_for_every_bot(*command) for command in (("install",), ("runner", "build"), ("projects",))) and owner_projects.returncode == 0 and installed() == newer,
         (owner_projects.stdout + owner_projects.stderr).strip())

    gh_log = Path(base_env["E2E_GH_LOG"])
    seen_gh = len(gh_log.read_text().splitlines())
    last = commit(source, "hermes/templates/refresh-marker", "fifth\n", "fifth kit commit")
    final = refresh()
    labels = [json.loads(line) for line in gh_log.read_text().splitlines()[seen_gh:] if line.startswith('["label", "create", "faker-kit"')]
    step("with the source reachable and the lock free, the owner's refresh takes the newest main",
         final.returncode == 0 and final.stdout.strip() == f"kit moved {newer[:12]} -> {last[:12]}" and installed() == last, (final.stdout + final.stderr).strip())

    step("refresh on a machine with no machine config and one registered project creates that project's faker-kit label with --force through the installer's config-less install",
         len(labels) == 1 and "acme/shop" in labels[0] and "--force" in labels[0] and "--color" in labels[0] and labels[0][labels[0].index("--color") + 1] == "0e8a16", json.dumps(labels))

    machine = state / "machine.yaml"
    machine.write_text("version: 1\nbootstrap_bot: ong-xay\nguard:\n  trusted_authors:\n    - Codertocat\nprojects:\n  - bot: meo-beo\n    project: shop\n    repo: acme/shop\n")
    machine.chmod(0o600)
    held = machine.read_bytes()
    newest = commit(source, "hermes/templates/refresh-marker", "sixth\n", "sixth kit commit")
    away = work / "cwd-away"
    away.mkdir()

    def host_update() -> tuple[subprocess.CompletedProcess[str], dict]:
        done = subprocess.run([str(wrapper), "host", "update", "--json", *(["--secret-stdin"] if credential.exists() else [])], env=env, cwd=away,
                              input=credential.read_text() if credential.exists() else None, capture_output=True, text=True, timeout=600)
        try:
            return done, json.loads(done.stdout)
        except ValueError:
            return done, {}

    done, moved = host_update()
    step("host update --json from another directory, with no clone and no ref, takes the source's newest main and prints one envelope with from and to",
         done.returncode == 0 and done.stdout.count("\n") == 1 and moved.get("ok") is True and moved["data"]["from_commit"] == last and moved["data"]["to_commit"] == newest
         and moved["data"]["changed"] is True and installed() == newest and [s["name"] for s in moved["data"]["steps"]] == ["kit", "reload_routes"]
         and machine.read_bytes() == held and stat.S_IMODE(machine.stat().st_mode) == 0o600, (done.stdout + done.stderr).strip()[:300])

    done, current = host_update()
    step("a second host update finds the kit current, reports changed false, and leaves machine.yaml byte for byte as it was",
         done.returncode == 0 and current["data"]["changed"] is False and current["data"]["to_commit"] == newest and machine.read_bytes() == held, (done.stdout + done.stderr).strip()[:300])

    newer_still = commit(source, "hermes/templates/refresh-marker", "seventh\n", "seventh kit commit")
    with (state / "refresh.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        done, busy = host_update()
    step("a host update that finds a refresh running returns update_in_progress and leaves the installed kit alone",
         done.returncode == 1 and busy.get("code") == "update_in_progress" and busy["ok"] is False and installed() == newest and newer_still != newest, (done.stdout + done.stderr).strip()[:300])

    (state / "kit-source").unlink()
    done, nosource = host_update()
    (state / "kit-source").write_text(str(source) + "\n")
    step("a host update with no recorded kit source returns kit_source_missing with contact_support and no path to run",
         done.returncode == 1 and nosource.get("code") == "kit_source_missing" and nosource["next"]["action"] == "contact_support", (done.stdout + done.stderr).strip()[:300])

    ran = subprocess.run([str(wrapper), "host", "update", "--json"], env={**env, "HERMES_HOME": str(hermes_home / "profiles" / "meo-beo")}, cwd=away, capture_output=True, text=True, timeout=120)
    step("a project bot runs host update with no owner credential: it returns ok and the kit moves to the newest commit",
         ran.returncode == 0 and json.loads(ran.stdout)["code"] == "ok" and installed() == newer_still, (ran.stdout + ran.stderr).strip()[:300])


def tree_state(root: Path) -> dict[str, str]:
    seen: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        if path.is_symlink():
            seen[relative] = f"link {path.readlink()}"
        elif path.is_file():
            seen[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        elif path.is_dir():
            seen[relative] = "dir"
    return seen


def refresh_claude_scenario(work: Path, step: Step, base_env: dict[str, str], fake_hermes: Path, fake_gh: Path, fake_claude: Path,
                            make_source: Callable[[Path], tuple[Path, str]]) -> None:
    home = work / "home"
    hermes_home = home / ".hermes"
    state = hermes_home / "faker-kit"
    state.mkdir(parents=True)
    source, first = make_source(work)
    git(source, "branch", "-M", "main")
    tools = work / "tools"
    tools.mkdir()
    shutil.copy2(fake_hermes, tools / "hermes")
    shutil.copy2(fake_gh, tools / "gh")
    shutil.copy2(fake_hermes.parent / "python3", tools / "python3")
    on_path = work / "on-path"
    on_path.mkdir()
    shutil.copy2(fake_claude, on_path / "claude")
    unit_path = f"{tools}:/usr/bin:/bin"
    env = {**base_env, "HOME": str(home), "FAKER_KIT_HOME": str(state), "PATH": f"{on_path}:{unit_path}"}
    env.pop("HERMES_HOME", None)
    wrapper = hermes_home / "bin" / "faker-kit"
    machine = state / "machine.yaml"

    def machine_config(subscription: bool) -> None:
        machine.write_text(f"version: 1\nbootstrap_bot: ong-xay\nclaude_subscription: {str(subscription).lower()}\nguard:\n  trusted_authors:\n    - Codertocat\n"
                           "projects:\n  - bot: meo-beo\n    project: shop\n    repo: acme/shop\n")
        machine.chmod(0o600)

    def unit_refresh() -> subprocess.CompletedProcess[str]:
        unit_env = {**env, "PATH": unit_path}
        unit_env.pop("FAKER_KIT_CLAUDE_BIN", None)
        return subprocess.run([str(wrapper), "refresh"], env=unit_env, capture_output=True, text=True, timeout=600)

    def installed() -> str:
        return (state / "installed-ref").read_text().strip()

    def recorded() -> str:
        return (state / "claude-path").read_text().strip() if (state / "claude-path").exists() else ""

    machine_config(True)
    done = subprocess.run(["bash", str(source / "hermes" / "install.sh"), "--ref", first, "--source", str(source), "--no-gateway"], env=env, capture_output=True, text=True, timeout=300)
    step("install on a subscription machine with claude on PATH works as before and records claude's absolute path beside the installed ref",
         done.returncode == 0 and installed() == first and recorded() == str(on_path / "claude"), (done.stdout + done.stderr).strip()[-300:])

    second = commit(source, "hermes/templates/refresh-marker", "second\n", "second kit commit")
    moved = unit_refresh()
    step("the post-update step on a PATH with no claude uses the recorded path and moves the kit",
         moved.returncode == 0 and moved.stdout.strip() == f"kit moved {first[:12]} -> {second[:12]}" and installed() == second and recorded() == str(on_path / "claude"),
         (moved.stdout + moved.stderr).strip())

    shutil.rmtree(on_path)
    known = home / ".npm-global" / "bin"
    known.mkdir(parents=True)
    shutil.copy2(fake_claude, known / "claude")
    third = commit(source, "hermes/templates/refresh-marker", "third\n", "third kit commit")
    moved = unit_refresh()
    step("the post-update step with a stale recorded path falls through to ~/.npm-global/bin, moves the kit and records the new path",
         moved.returncode == 0 and moved.stdout.strip() == f"kit moved {second[:12]} -> {third[:12]}" and installed() == third and recorded() == str(known / "claude"),
         (moved.stdout + moved.stderr).strip())

    (known / "claude").unlink()
    fourth = commit(source, "hermes/templates/refresh-marker", "fourth\n", "fourth kit commit")
    before = tree_state(hermes_home)
    absent = unit_refresh()
    step("the post-update step with no claude anywhere fails in the preflight, names every place it looked and the one fix, and leaves every file under ~/.hermes byte for byte as it was",
         absent.returncode == 1 and "Claude Code was not found" in absent.stderr and "PATH (" in absent.stderr and str(state / "claude-path") in absent.stderr
         and str(known) in absent.stderr and str(home / ".local" / "bin") in absent.stderr and str(home / ".claude" / "local") in absent.stderr
         and "npm install -g @anthropic-ai/claude-code, then claude auth login, then run the update again" in absent.stderr
         and "the installed kit was not changed" in absent.stderr and installed() == third and tree_state(hermes_home) == before and fourth != third,
         (absent.stdout + absent.stderr).strip())

    machine_config(False)
    plain = unit_refresh()
    step("a machine that does not use the subscription provider needs no claude: the same step moves the kit",
         plain.returncode == 0 and plain.stdout.strip() == f"kit moved {third[:12]} -> {fourth[:12]}" and installed() == fourth, (plain.stdout + plain.stderr).strip())


def path_without_python(into: Path) -> None:
    into.mkdir()
    for folder in (Path("/usr/bin"), Path("/bin")):
        for tool in folder.iterdir():
            if not tool.name.startswith("python") and not (into / tool.name).is_symlink():
                (into / tool.name).symlink_to(tool)


def script(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o755)
    return path


def interpreter(path: Path, too_old_when: str, runs_scripts: bool) -> Path:
    real = shlex.quote(sys.executable)
    pretend = "import sys; sys.version_info = (3, 9, 6); exec(sys.argv.pop(1))"
    script_line = f'exec {real} "$@"' if runs_scripts else 'echo "ImportError: cannot import name \'UTC\' from \'datetime\'" >&2; exit 1'
    return script(path, f'''if {too_old_when}; then
  if [ "$1" = -c ]; then shift; exec {real} -c "{pretend}" "$@"; fi
  {script_line}
fi
exec {real} "$@"''')


def install_python_scenario(work: Path, step: Step, base_env: dict[str, str], fake_hermes: Path, make_source: Callable[[Path], tuple[Path, str]]) -> None:
    home = work / "home"
    hermes_home = home / ".hermes"
    state = hermes_home / "faker-kit"
    source, first = make_source(work)
    git(source, "branch", "-M", "main")
    system = work / "system"
    path_without_python(system)
    script(work / "tools" / "hermes", f'exec {shlex.quote(sys.executable)} {shlex.quote(str(fake_hermes))} "$@"')
    refuses = work / "newer-python-needed"
    current = interpreter(work / "current" / "python3", f"[ -e {shlex.quote(str(refuses))} ]", runs_scripts=True)
    old = interpreter(work / "old" / "python3", "true", runs_scripts=False)
    other = interpreter(work / "other" / "python3", "false", runs_scripts=True)
    wrapper = hermes_home / "bin" / "faker-kit"

    def env_with(*pythons: Path, **extra: str) -> dict[str, str]:
        path = os.pathsep.join([*(str(p.parent) for p in pythons), str(work / "tools"), str(system)])
        env = {**base_env, "HOME": str(home), "FAKER_KIT_HOME": str(state), "PATH": path, **extra}
        env.pop("HERMES_HOME", None)
        if "HERMES_PYTHON" not in extra:
            env.pop("HERMES_PYTHON", None)
        return env

    def install(ref: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(source / "hermes" / "install.sh"), "--ref", ref, "--source", str(source), "--no-gateway"],
                              env=env, capture_output=True, text=True, timeout=300)

    def refresh(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(wrapper), "refresh"], env=env, capture_output=True, text=True, timeout=600)

    def installed() -> str:
        return (state / "installed-ref").read_text().strip()

    def head() -> str:
        return git(state / "kit", "rev-parse", "HEAD")

    def runs_on(python: Path) -> bool:
        return f"\npy='{python}'\n" in wrapper.read_text()

    def works() -> bool:
        return subprocess.run([str(wrapper), "--help"], env=env_with(old), capture_output=True, text=True, timeout=120).returncode == 0

    def links_resolve() -> bool:
        return all(link.exists() for link in (state / "all-skills").iterdir())

    def said(done: subprocess.CompletedProcess[str]) -> str:
        return (done.stdout + done.stderr).strip()[-400:]

    done = install(first, env_with(current))
    step("install.sh on a usable python3 writes a launcher that runs on it", done.returncode == 0 and runs_on(current) and works(), said(done))

    second = commit(source, "hermes/templates/refresh-marker", "second\n", "second kit commit")
    moved = refresh(env_with(old))
    step("refresh with an older python3 first in PATH keeps the launcher's Python and moves the kit",
         moved.returncode == 0 and installed() == second == head() and runs_on(current) and works(), said(moved))

    third = commit(source, "hermes/templates/refresh-marker", "third\n", "third kit commit")
    done = install(third, env_with(old))
    step("install.sh with an older python3 first in PATH keeps the launcher's Python and moves the kit",
         done.returncode == 0 and installed() == third == head() and runs_on(current) and works(), said(done))

    fourth = commit(source, "hermes/templates/refresh-marker", "fourth\n", "fourth kit commit")
    refresh(env_with(current, HERMES_PYTHON=str(old)))
    before = tree_state(hermes_home)
    explicit = [install(fourth, env_with(current, HERMES_PYTHON=str(old))), refresh(env_with(current, HERMES_PYTHON=str(old)))]
    step("an unusable explicit HERMES_PYTHON is refused by install.sh and refresh with the version needed, though a usable python3 is in PATH, and nothing changes",
         all(d.returncode == 1 and "HERMES_PYTHON must name an executable Python 3.11+" in d.stderr for d in explicit)
         and tree_state(hermes_home) == before and installed() == third, " / ".join(said(d) for d in explicit))

    refuses.touch()
    none = [install(fourth, env_with(old)), refresh(env_with(old))]
    step("with no usable Python, install.sh and refresh name the version needed and change nothing under ~/.hermes",
         all(d.returncode == 1 and "No usable Python 3.11+" in d.stderr for d in none) and tree_state(hermes_home) == before and installed() == third == head(),
         " / ".join(said(d) for d in none))
    refuses.unlink()

    launcher = wrapper.read_bytes()
    git(source, "rm", "-q", "hermes/templates/refresh-marker")
    (source / "plugins" / "pstack" / "skills" / "added").mkdir()
    (source / "plugins" / "pstack" / "skills" / "added" / "SKILL.md").write_text("# added\n")
    broken = commit(source, "hermes/bin/faker_kit.py", "raise SystemExit('this kit cannot install')\n", "a kit that fails after the checkout")
    for entry, run_entry in (("install.sh", lambda: install(broken, env_with(other))), ("refresh", lambda: refresh(env_with(old)))):
        failed = run_entry()
        step(f"{entry} failing after the checkout leaves the previous launcher and kit working, at the commit installed-ref names",
             failed.returncode == 1 and "this kit cannot install" in failed.stderr and installed() == third == head() and wrapper.read_bytes() == launcher
             and (state / "kit" / "hermes" / "templates" / "refresh-marker").read_text() == "third\n" and links_resolve() and works()
             and not list((hermes_home / "bin").glob("faker-kit.*")), said(failed))

    current.unlink()
    gone = subprocess.run([str(wrapper), "--help"], env=env_with(old), capture_output=True, text=True, timeout=120)
    step("a launcher whose Python is gone refuses an older python3 in PATH and names the version needed",
         gone.returncode == 1 and "needs Python 3.11+" in gone.stderr and "ImportError" not in gone.stderr, said(gone))
