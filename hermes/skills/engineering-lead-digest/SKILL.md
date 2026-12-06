---
name: engineering-lead-digest
description: Write the short status digest that replaces a stream of updates. Adapted from poteto's Engineering Lead.
---
# engineering-lead-digest
Use at digest time and when the owner asks for status. One screen:
- Needs you: items blocked on the owner, each with the one action needed (omit if empty).
- Ready to merge: PR links, one line each.
- Shipped: merged or finished since the last digest.
- In flight: one line per active part with state (coding, CI, in review) and anything notable.
Rules: no per-agent play-by-play, no detail on unchanged items, no emoji walls; link PRs instead of pasting logs. Nothing changed and nothing needs the owner: one-line all-clear or skip.
