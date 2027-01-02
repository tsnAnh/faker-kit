#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: setup.sh

Install the pinned tools faker-kit uses to run a local coding agent over ACP: the Python ACP SDK, the Codex and
Claude Code ACP adapters, and the sandbox that keeps an agent inside its unit's folder. The owner runs it once, and
again when a launch says the versions moved. It writes only ~/.hermes/faker-kit/acp/kit and signs in to nothing.

It needs Python 3.11+ (HERMES_PYTHON, else python3) and Node 22.12+ with npm. On Linux the sandbox also needs
bubblewrap, socat and ripgrep.
Then list the agents under acp_agents in ~/.hermes/faker-kit/machine.yaml; hermes/templates/machine.yaml has an example.
USAGE
}

die() { printf 'setup.sh: %s\n' "$*" >&2; exit 1; }

case "${1:-}" in
  '') ;;
  -h|--help) usage; exit 0 ;;
  *) die "unknown argument $1. Run --help for usage." ;;
esac

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
kit=${FAKER_KIT_HOME:-$HOME/.hermes/faker-kit}/acp/kit
py=${HERMES_PYTHON:-python3}
"$py" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || die "$py must be Python 3.11 or newer"
node -e 'const [a, b] = process.versions.node.split(".").map(Number); process.exit(a > 22 || (a === 22 && b >= 12) ? 0 : 1)' || die "Node 22.12 or newer must be on PATH"

umask 077
mkdir -p "$kit/node"
rm -f "$kit/pins.sha256"
"$py" -m venv --clear "$kit/venv"
"$kit/venv/bin/python" -m pip install --quiet --disable-pip-version-check --require-hashes -r "$here/requirements.txt"
cp "$here/package.json" "$here/package-lock.json" "$kit/node/"
npm ci --prefix "$kit/node" --ignore-scripts --no-audit --no-fund --loglevel=error
"$py" -c 'import hashlib, pathlib, sys
here = pathlib.Path(sys.argv[1])
print(hashlib.sha256(b"\0".join((here / name).read_bytes() for name in ("requirements.txt", "package.json", "package-lock.json"))).hexdigest())' "$here" > "$kit/pins.sha256"
printf 'local agent tools installed in %s\n' "$kit"
