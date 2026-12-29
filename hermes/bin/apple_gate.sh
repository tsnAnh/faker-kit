#!/bin/sh
kit_home=$1 py=$2 real=$3/$4 tool=$4
shift 4

[ -n "${HERMES_HOME:-}" ] || exec "$real" "$@"
[ "${FAKER_KIT_APPLE_GATE:-}" != held ] || exec "$real" "$@"
if [ "$tool" = xcrun ]; then
  case " $* " in
    *" xcodebuild "*) ;;
    *" simctl "*)
      case " $* " in
        *" boot "* | *" bootstatus "*) ;;
        *) exec "$real" "$@" ;;
      esac ;;
    *) exec "$real" "$@" ;;
  esac
fi
[ -x "$py" ] || exec "$real" "$@"
exec "$py" -I "${0%/*}/apple_gate.py" "$kit_home" "$real" "$@"
