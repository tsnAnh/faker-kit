from __future__ import annotations

CI_RULE = (
    "CI rule: never wait for CI or sleep, poll or loop on `gh run`, `gh pr checks` or the check-runs API: "
    "push, open the pull request, post the summary, end. Read a finished run's logs when a follow-up names a red check. "
    "Before the last push run what the pull request workflows run, format check included; install a missing toolchain from its official release; "
    "use HTTPS for a private SSH git dependency (local `url.insteadOf`, no token in a file)."
)
CI_FOOTER = f"\n{CI_RULE}\n"
