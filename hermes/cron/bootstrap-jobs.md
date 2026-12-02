# Bootstrap bot scheduled jobs

`faker-kit install` creates these jobs in the bootstrap bot's profile only when the machine has no chief of staff bot, and removes them once it has one: the chief's `chief-jobs.md` then carries the same job. Each `##` heading is the job name, and its schedule, delivery, mode, script, and prompt come from the lines under it, the same way `chief-jobs.md` gives the chief its jobs. `{bot}` becomes the bootstrap bot's profile name. Edit them here, then run `hermes/install.sh` again.

`faker-kit-webhooks` is a `no-agent` script job: no model turn. Its script, `faker-kit-webhooks-gate.py`, runs `faker-kit webhooks heal` and delivers the command's stdout to this bot's chat verbatim; a quiet run prints nothing and writes no message.

## faker-kit-webhooks

Schedule: `every 10m`
Deliver: `bot-chat:{bot}`
Mode: `no-agent`
Script: `faker-kit-webhooks-gate.py`
Prompt: `Check every project's GitHub webhooks and tell the owner only what needs them.`
