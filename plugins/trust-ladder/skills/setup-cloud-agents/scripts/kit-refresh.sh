#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: kit-refresh.sh [CONFIG_DIR]

Bring the kit checkout this script lives in to the newest FAKER_KIT_REF (default: main).
Runs at every cloud session start, because the cloud keeps one image of the machine for
days and the kit in it stays as old as the image. Does nothing outside a checkout
that environment-setup.sh installed, or without FAKER_KIT_READ_TOKEN. When the fetch
fails the session keeps the kit it has. The log is CONFIG_DIR/faker-kit-setup.log.
USAGE
}

refresh() {
  local kit_dir config_dir url ref old header
  kit_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../../.." && pwd)
  config_dir=${1:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}}
  [ -f "$kit_dir/.faker-kit-installed" ] && [ -n "${FAKER_KIT_READ_TOKEN:-}" ] || return 0
  exec >>"$config_dir/faker-kit-setup.log" 2>&1
  url=${FAKER_KIT_URL:-https://github.com/tsnAnh/faker-kit.git}
  ref=${FAKER_KIT_REF:-main}
  old=$(git -C "$kit_dir" rev-parse HEAD)
  export GIT_TERMINAL_PROMPT=0
  if [[ $url == https://github.com/* ]]; then
    header="Authorization: Basic $(printf 'x-access-token:%s' "$FAKER_KIT_READ_TOKEN" | base64 | tr -d '\n')"
    export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0=$header
  fi
  if ! git -C "$kit_dir" fetch -q --depth 1 "$url" "$ref"; then
    echo "faker-kit could not refresh; the session keeps ${old:0:12}"
    return 0
  fi
  [ "$(git -C "$kit_dir" rev-parse FETCH_HEAD)" != "$old" ] || return 0
  git -C "$kit_dir" checkout -q -f FETCH_HEAD
  python3 "$kit_dir/plugins/trust-ladder/skills/setup-cloud-agents/scripts/kit_links.py" --kit "$kit_dir" --config "$config_dir"
  echo "faker-kit refreshed from ${old:0:12} to $(git -C "$kit_dir" rev-parse --short=12 HEAD)"
}

case "${1:-}" in
  -h | --help) usage ;;
  *) refresh "$@" ;;
esac
exit 0
