#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: install.sh --ref COMMIT [--source URL_OR_DIR] [--bootstrap-bot NAME] [--provider P --model M] [--claude-subscription] [--no-gateway]

Install the faker-kit Hermes module on this machine, pinned to one kit commit. Run it again
with a new commit to move every bot to it; it keeps guard.yaml, bots.yaml, job state, and
anything in a profile it does not own.

  --ref COMMIT           Full 40-character kit commit
  --source SRC           Kit repository (default: https://github.com/tsnAnh/faker-kit.git)
  --bootstrap-bot NAME   Create or refresh the bootstrap bot, the one that sets up projects.
                         Any Hermes profile name: lowercase letters, digits, - and _.
  --model M              Model for the bootstrap bot (only with --bootstrap-bot)
  --provider P           Hermes provider id for the bootstrap bot, given together with --model
                         (only with --bootstrap-bot; not with --claude-subscription)
  --claude-subscription  Run the bootstrap bot's model on your Claude subscription through the
                         logged-in Claude Code CLI (only with --bootstrap-bot)
  --no-gateway           Do not install or start the default profile's shared gateway. One already running an older
                         guard is still asked to restart once no turn is running

Project bots are not created here. Ask the bootstrap bot for a new project; it runs
faker-kit add-project, which you approve.

When ~/.hermes/faker-kit/machine.yaml exists (faker-kit install --config keeps a copy there), it also
runs faker-kit install --config on it, which refreshes the bots, the guard settings, and the GitHub
webhook routes, and faker-kit runner up --config on it, which starts the CI runners.

It writes, under ~/.hermes:
  faker-kit/kit/            the kit at COMMIT; every bot's files come from here
  faker-kit/guard.yaml      the policy, written once from hermes/templates/guard.yaml
  faker-kit/bots.yaml       each bot's role, project, and repository; only faker-kit writes it
  bin/faker-kit             the one command every bot and the owner run
  faker-kit                 a symlink to it next to the hermes executable, which is on every bot terminal's PATH
  faker-kit/apple-bin/      on a Mac, xcrun and xcodebuild launchers, linked the same way: bots run one Xcode job and
                            open one simulator at a time; every other command, and a person's own terminal, goes
                            straight to Apple's tool
  faker-kit/apple-path.sh   on a Mac, puts apple-bin first on a bot terminal's PATH (terminal.shell_init_files)
  profiles/<bot>/           for each bot in bots.yaml: SOUL.md, config, the guard plugin, its skill

It needs Python 3.11+: HERMES_PYTHON when set, else the first usable of python3 on PATH, the one the current
launcher runs on, Hermes's own, and python3.11 to 3.14 on PATH. It stops before changing anything if none is usable,
or if a file it did not write is at one of the bin/ paths. A file it did not
write next to the hermes executable is left alone with a warning.
USAGE
}

die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

exec_line='^exec .*faker_kit\.py'"'"'? "[$]@"$'

is_kit_wrapper() {
  local path=$1 line n=0 second='' found=''
  [ -f "$path" ] && [ ! -L "$path" ] || return 1
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1))
    [ "$n" = 2 ] && second=$line
    [[ $line =~ $exec_line ]] && found=1
  done < "$path"
  [[ $second == 'export FAKER_KIT_HOME='* && -n $found ]]
}

shell_quote() {
  local s=$1 sq="'" q="'\\''"
  printf "'%s'" "${s//$sq/$q}"
}

ref='' source=https://github.com/tsnAnh/faker-kit.git bootstrap_bot='' model='' provider='' claude_subscription='' gateway=1
while [ $# -gt 0 ]; do
  case "$1" in
    --ref) ref=$2; shift 2 ;;
    --source) source=$2; shift 2 ;;
    --bootstrap-bot) bootstrap_bot=$2; shift 2 ;;
    --model) model=$2; shift 2 ;;
    --provider) provider=$2; shift 2 ;;
    --claude-subscription) claude_subscription=1; shift ;;
    --no-gateway) gateway=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown argument $1. Run --help for usage." ;;
  esac
done
[[ $ref =~ ^[0-9a-f]{40}$ ]] || die "--ref must be a full 40-character commit"
[ ! -d "$source" ] || source=$(cd "$source" && pwd)
[ -z "$model" ] || [ -n "$bootstrap_bot" ] || die "--model needs --bootstrap-bot"
[ -z "$claude_subscription" ] || [ -n "$bootstrap_bot" ] || die "--claude-subscription needs --bootstrap-bot"
[ -z "$provider" ] || [ -n "$bootstrap_bot" ] || die "--provider needs --bootstrap-bot"
command -v hermes >/dev/null || die "hermes is not on PATH; install Hermes Agent first"

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
kit_home=${FAKER_KIT_HOME:-$HOME/.hermes/faker-kit}
root=$(dirname "$kit_home")
kit=$kit_home/kit

path=$root/bin/faker-kit
if { [ -e "$path" ] || [ -L "$path" ]; } && ! is_kit_wrapper "$path"; then
  die "$path exists and is not a kit wrapper; move it aside, then run install.sh again"
fi

usable_python() {
  [ -n "$1" ] && "$1" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1
}
launcher_python() {
  local line sq="'" q="'\\''"
  [ -f "$path" ] || return 0
  while IFS= read -r line; do
    [[ $line == py=\'*\' ]] || continue
    line=${line#py=\'}
    line=${line%\'}
    printf '%s\n' "${line//"$q"/$sq}"
    return 0
  done < "$path"
}
python_candidates() {
  local shebang=''
  command -v python3 || true
  launcher_python
  IFS= read -r shebang < "$(command -v hermes)" || true
  case $shebang in
    '#!'/*python*) printf '%s\n' "${shebang#\#!}" ;;
  esac
  type -aP python3.14 python3.13 python3.12 python3.11 python3 || true
}
py=''
if [ "${HERMES_PYTHON+x}" = x ]; then
  py=$HERMES_PYTHON
  usable_python "$py" || die "HERMES_PYTHON must name an executable Python 3.11+; nothing was changed"
else
  while IFS= read -r candidate; do
    if usable_python "$candidate"; then
      py=$candidate
      break
    fi
  done < <(python_candidates)
  [ -n "$py" ] || die "No usable Python 3.11+; install one or set HERMES_PYTHON to its executable path; nothing was changed"
fi

previous=''
read -r previous 2>/dev/null < "$kit_home/installed-ref" || true
if ! [[ $previous =~ ^[0-9a-f]{40}$ ]] || [ "$previous" = "$ref" ] || ! git -C "$kit" cat-file -e "$previous^{commit}" 2>/dev/null; then
  previous=''
fi
kept_launcher=''
profiles_touched=''
committed=''
restore_previous() {
  [ -z "$kept_launcher" ] || mv -f "$kept_launcher" "$path" || return 1
  bash "$here/../plugins/trust-ladder/skills/setup-cloud-agents/scripts/install-kit-skills.sh" \
    --ref "$previous" --source "$kit" --checkout "$kit" --dest "$kit_home/all-skills" >/dev/null 2>&1 || return 1
}
on_exit() {
  local status=$? config=() note=''
  trap - EXIT
  rm -f "$path.tmp.$$"
  if [ -z "$committed" ] && [ -n "$previous" ]; then
    [ "$status" != 0 ] || status=1
    if ! restore_previous; then
      note="could not restore the previous kit; run install.sh --ref $previous"
    else
      note="kept the previous kit at $previous"
      if [ -n "$profiles_touched" ]; then
        [ ! -f "$machine" ] || config=(--config "$machine")
        local again=0
        owner_kit "$py" "$kit/hermes/bin/faker_kit.py" install ${config[@]+"${config[@]}"} >/dev/null 2>&1 || again=$?
        case $again in
          0|5) ;;
          *) note="$note; its bot profiles were not rewritten, so run install.sh again once the cause is fixed" ;;
        esac
      fi
    fi
    printf 'install.sh: %s\n' "$note" >&2
  fi
  [ -z "$kept_launcher" ] || rm -f "$kept_launcher"
  exit "$status"
}

mkdir -p "$root/bin"
mkdir -p "$kit_home"
chmod 700 "$kit_home"
trap on_exit EXIT
if [ -n "$previous" ] && usable_python "$(launcher_python)"; then
  cp -p "$path" "$path.previous.$$"
  kept_launcher=$path.previous.$$
fi
bash "$here/../plugins/trust-ladder/skills/setup-cloud-agents/scripts/install-kit-skills.sh" \
  --ref "$ref" --source "$source" --checkout "$kit" --dest "$kit_home/all-skills" >/dev/null
[ "$(git -C "$kit" rev-parse HEAD)" = "$ref" ] || die "kit checkout is not at $ref"
pkg=$kit/hermes
[ -f "$pkg/bin/faker_kit.py" ] || die "kit $ref has no hermes/bin/faker_kit.py; pin a newer commit"

if [ ! -f "$kit_home/guard.yaml" ]; then
  install -m 600 "$pkg/templates/guard.yaml" "$kit_home/guard.yaml"
  printf 'wrote %s; set trusted_authors to your GitHub login\n' "$kit_home/guard.yaml"
fi

printf '#!/usr/bin/env bash\nexport FAKER_KIT_HOME=%s\npy=%s\n[ -x "$py" ] || { py=$(command -v python3) && "$py" -c "import sys; sys.exit(sys.version_info < (3, 11))"; } || { echo "faker-kit: its Python is gone and it needs Python 3.11+; run hermes/install.sh again" >&2; exit 1; }\nexec "$py" %s "$@"\n' \
  "$(shell_quote "$kit_home")" "$(shell_quote "$py")" "$(shell_quote "$pkg/bin/faker_kit.py")" > "$path.tmp.$$"
chmod 755 "$path.tmp.$$"
mv -f "$path.tmp.$$" "$path"

link_on_hermes_path() {
  local name=$1 path=$2 ours=$3 hermes_bin dir link home_dir
  hermes_bin=$(command -v hermes)
  case $hermes_bin in /*) ;; *) return 0 ;; esac
  dir=$(CDPATH='' cd -- "$(dirname -- "$hermes_bin")" 2>/dev/null && pwd -P) || return 0
  home_dir=$(CDPATH='' cd -- "$HOME" 2>/dev/null && pwd -P) || return 0
  link=$dir/$name
  [ "$link" != "$(CDPATH='' cd -- "$(dirname -- "$path")" 2>/dev/null && pwd -P)/$name" ] || return 0
  case $dir/ in
    "$home_dir"/*) ;;
    *) printf 'install.sh: warning: %s is outside your home folder; not linking %s there, so bots may not find it on their terminal PATH\n' "$dir" "$name" >&2
       return 0 ;;
  esac
  if [ -L "$link" ] && [ "$(readlink "$link")" = "$path" ]; then
    return 0
  fi
  if [ -L "$link" ] && [ ! -e "$link" ] && case $(readlink "$link") in */.hermes/$ours) true ;; *) false ;; esac; then
    rm -f "$link"
  fi
  if [ -e "$link" ] || [ -L "$link" ]; then
    printf 'install.sh: warning: %s exists and is not the faker-kit launcher link; bots may not find %s on their terminal PATH\n' "$link" "$name" >&2
    return 0
  fi
  ln -s "$path" "$link" 2>/dev/null \
    || printf 'install.sh: warning: cannot write %s; bots may not find %s on their terminal PATH\n' "$dir" "$name" >&2
}
link_on_hermes_path faker-kit "$path" bin/faker-kit

install_apple_gate() {
  local tool launcher path
  [ "$(uname -s)" = Darwin ] || return 0
  mkdir -p "$kit_home/apple-bin"
  for tool in xcrun xcodebuild; do
    launcher=$kit_home/apple-bin/$tool
    printf '#!/bin/sh\ngate=%s\n[ -r "$gate" ] || exec /usr/bin/%s "$@"\nexec /bin/sh "$gate" %s %s /usr/bin %s "$@"\n' \
      "$(shell_quote "$pkg/bin/apple_gate.sh")" "$tool" "$(shell_quote "$kit_home")" "$(shell_quote "$py")" "$tool" > "$launcher.tmp.$$"
    chmod 755 "$launcher.tmp.$$"
    mv -f "$launcher.tmp.$$" "$launcher"
    link_on_hermes_path "$tool" "$launcher" "faker-kit/apple-bin/$tool"
  done
  path=$kit_home/apple-path.sh
  printf 'case ":$PATH:" in *:%s:*) ;; *) PATH=%s:$PATH; export PATH ;; esac\n' \
    "$(shell_quote "$kit_home/apple-bin")" "$(shell_quote "$kit_home/apple-bin")" > "$path.tmp.$$"
  mv -f "$path.tmp.$$" "$path"
}
install_apple_gate

export FAKER_KIT_HOME=$kit_home
unset HERMES_HOME
machine=$kit_home/machine.yaml
owner_kit() {
  if [ -f "$kit_home/host-secret" ]; then "$@" --secret-stdin < "$kit_home/host-secret"; else "$@"; fi
}
runner_failed=''
projects_failed=''
profiles_touched=1
if [ -f "$machine" ]; then
  install_status=0
  owner_kit "$py" "$pkg/bin/faker_kit.py" install --config "$machine" ${bootstrap_bot:+--bootstrap-bot "$bootstrap_bot"} ${model:+--model "$model"} ${provider:+--provider "$provider"} ${claude_subscription:+--claude-subscription} >/dev/null \
    || install_status=$?
  case $install_status in
    0) ;;
    5) projects_failed=1 ;;
    *) die "faker-kit install --config $machine failed; fix the config, then run install.sh again" ;;
  esac
  if owner_kit "$py" "$pkg/bin/faker_kit.py" runner up --config "$machine" >/dev/null; then
    printf 'refreshed the bots, webhook routes, and CI runner services from %s\n' "$machine"
  else
    runner_failed=1
    printf 'install.sh: faker-kit runner up --config %s failed; the CI runner services are not refreshed (is Docker running?)\n' "$machine" >&2
  fi
else
  owner_kit "$py" "$pkg/bin/faker_kit.py" install ${bootstrap_bot:+--bootstrap-bot "$bootstrap_bot"} ${model:+--model "$model"} ${provider:+--provider "$provider"} ${claude_subscription:+--claude-subscription} >/dev/null
fi
[ -z "$bootstrap_bot" ] || printf 'bootstrap bot %s ready; add it in Hermes Desktop Bot Mode and ask it for a project\n' "$bootstrap_bot"

if [ "$gateway" = 1 ]; then
  hermes -p default gateway install >/dev/null
  hermes -p default gateway restart >/dev/null 2>&1 || hermes -p default gateway start >/dev/null
fi

write_record() {
  printf '%s\n' "$2" > "$kit_home/.$1.tmp.$$" && mv -f "$kit_home/.$1.tmp.$$" "$kit_home/$1"
}
if [ -z "$runner_failed" ] && [ -z "$projects_failed" ]; then
  write_record kit-source "$source"
  write_record installed-ref "$ref"
  committed=1
fi
if [ "$gateway" = 0 ]; then
  "$py" "$pkg/bin/faker_kit.py" gateway restart --if-stale \
    || printf 'install.sh: warning: the running gateway may keep an older guard; run faker-kit gateway restart\n' >&2
fi

if [ -z "$runner_failed$projects_failed" ] || [ -z "$previous" ]; then
  printf 'faker-kit Hermes module installed at kit %s.\n' "$ref"
fi
[ -z "$runner_failed" ] || die "the CI runner services were not refreshed; fix the cause, then run install.sh again"
[ -z "$projects_failed" ] || die "a project's launch checkout was not prepared (named above); fix the cause, then run faker-kit refresh or install.sh again"
