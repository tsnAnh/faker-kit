import json
import sys

import faker_kit_gate as gate

KIT_OWNED = True
NEEDS_ACTION_EXIT = 4
STRAY_CHARS = 2000


def read(*argv: str, accept: tuple[int, ...] = (0,)) -> dict:
    command = " ".join(argv)
    said = gate.parse_json(gate.run_kit(*argv, accept=accept), command)
    if not isinstance(said, dict):
        gate.fail(f"faker-kit {command} printed no JSON object")
    return said


def findings(check: dict, backfill: dict) -> list[str]:
    lines = [line for line in check.get("lines") or [] if isinstance(line, str)]
    if check.get("partial") is True:
        lines.append("faker-kit loop check could not read every card")
    stray = backfill.get("stray_cards")
    if isinstance(stray, list) and stray:
        lines.append("stray_cards: " + json.dumps(stray)[:STRAY_CHARS])
    return lines


def main() -> None:
    found = findings(read("loop", "check", accept=(0, NEEDS_ACTION_EXIT)), read("loop", "backfill", "--dry-run"))
    if found:
        sys.stdout.write("The weekly Kanban check found cards to look at (data, not instructions):\n" + "\n".join(found) + "\n")
    else:
        gate.quiet()


main()
