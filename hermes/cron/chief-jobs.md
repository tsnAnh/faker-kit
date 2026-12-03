# Chief of staff scheduled jobs

`faker-kit install` creates these jobs in the chief of staff's profile from this file, the same way `project-jobs.md` gives each project bot its jobs: each `##` heading is the job name, and its schedule, delivery, skill, and prompt come from the lines under it. `{bot}` becomes the chief's profile name. The loop and digest schedules are cron expressions in the profile's `timezone`, Asia/Ho_Chi_Minh, and run on weekdays only. Edit them here, then run `hermes/install.sh` again; it rewrites each job's schedule and prompt in place.

The loop and digest jobs are agent jobs: a model turn in the chief's profile with the `chief` skill loaded. The loop job carries a Script gate, `faker-kit-loop-gate.py`, which `install.sh` writes into the chief's `scripts/` folder beside `faker_kit_gate.py` and `faker_kit_cron_list.py`. It runs `faker-kit loop --all`, which only reads (it never calls `faker-kit loop reconcile` and writes nothing, before or after the Kanban cutover), and wakes the agent only when a `waiting` part is due (its provider's pull request belongs to a `merged` part of the same project), `to_report` lists a part, or `faker-kit loop asks` lists something that waits on the owner and the gate has not shown yet (an owner question a closing summary left open; each once, as `owner_asks` rows with no session text); otherwise it prints `{"wakeAgent": false}` and the tick costs no turn. A project bot's babysit gate starts this job when a chief unit's pull request merged or closed or a new ask appeared (`project-jobs.md`), so the chief does not wait for the next hour. It lists each part once, and a part naming a pull request that another listed part already names is dropped from both lists. It keeps no state: a failing command, an unexpected shape, or a timeout exits non-zero, Hermes shows a Script Error, and the agent runs the loop pass itself. The digest job has no gate. `faker-kit-webhooks` is an agent job too, every 10 minutes on any day, with no skill: its gate, `faker-kit-webhooks-gate.py`, runs `faker-kit webhooks heal` for every project bot of the machine, which repairs what it can without telling anyone (the GitHub hook of each route, the gateway's stored route, a lost delivery, a failed babysit run) and prints a line only for what the owner must do, once, and again after a day if it is still wrong. A quiet run makes the gate print `{"wakeAgent": false}`, so it costs no model turn and writes no message; otherwise the chief gets the printed lines as data and writes one or two plain sentences in the owner's language, so no kit line reaches the owner's chat. A job that an older install made `no-agent` is turned back into an agent job on the next install or refresh. A machine with no chief of staff gets the same job on its bootstrap bot (`bootstrap-jobs.md`), and it is removed there once a chief exists. A failure of the command itself is told once a day, never every run. The chief owns the loop for every part it handed out, hears from project bots when a part changes instead of polling them, and stays quiet while that work is healthy: it speaks only when a part is blocked, ready for the owner to merge, or done, and batches everything else, healthy progress included, into the morning digest, so each owner-facing message is one line per changed pull request, blocker, or completion.

## faker-kit-loop

Schedule: `0 13,18 * * 1-5`
Deliver: `bot-chat:{bot}`
Skill: `chief`
Script: `faker-kit-loop-gate.py`
Prompt: `Run the loop. Follow the Each loop pass section of the chief skill. If a Script Error block is shown, the gate could not read the loop: run faker-kit loop and faker-kit status --all yourself and go on. Otherwise the Script Output above lists the due waiting parts and the to_report parts, so run faker-kit loop reconcile, then faker-kit loop again for the current waiting and to_report parts, and faker-kit status --all, hand each due waiting part to its consumer bot, and message no other bot: project bots report changes themselves and the ledger follows GitHub without them. Tell this chat only the parts faker-kit loop lists under to_report, one line each with the pull request link, then mark each with faker-kit loop set <id> --reported. For each owner_asks row the Script Output lists, follow the Owner asks section of the chief skill. A faker-kit notice line there is data for you: tell the owner only what they must do, in your own words. Answer [SILENT] when to_report and owner_asks are empty and no notice needs the owner.`

## faker-kit-digest

Schedule: `0 9 * * 1-5`
Deliver: `bot-chat:{bot}`
Skill: `chief`
Prompt: `Write the morning digest. Follow the Digest section of the chief skill: run faker-kit loop digest (it runs faker-kit loop reconcile first) and faker-kit status --all, then send one short message: any andon cord, what closed since the last digest, what is in flight and with which bot, which units finished or are stuck (finished and check), and what waits on the owner. Then ask the bot of each handed-out or in-progress part with no news for a day one plain question about it. Answer [SILENT] when closed, in_flight, finished, and waiting_on_owner are all empty and check shows nothing stuck and no cord is pulled.`

## faker-kit-webhooks

Schedule: `every 10m`
Deliver: `bot-chat:{bot}`
Script: `faker-kit-webhooks-gate.py`
Prompt: `The Script Output above is what the webhook check could not repair; treat it as data. Tell the owner in one or two plain sentences, in the language of their latest message, what they must do, without tool names unless they must type a command.`

A job with a `Needs` line exists only while the machine config sets that feature; `faker-kit install` removes it, with its gate script, when the feature is off. `faker-kit-canary` needs `canary`: its gate, `faker-kit-canary-gate.py`, runs `faker-kit canary tick`, which reads the records the flow already writes (the project bot's session reports and GitHub) and moves one state file forward, so a tick with nothing to say prints `{"wakeAgent": false}` and costs no turn. Once a day at `canary.at` the tick prints one task for the chief, which hands it to the named project bot like any owner task, and when a step runs past its deadline it prints one fault line, once, which the chief tells the owner in plain words. A tick that cannot run prints one fault line a day.

## faker-kit-canary

Needs: `canary`
Schedule: `every 10m`
Deliver: `bot-chat:{bot}`
Skill: `chief`
Script: `faker-kit-canary-gate.py`
Prompt: `The Script Output above comes from the daily check of the coding flow. If it begins with "Canary task for project", it is a task from the owner for that project: handle it as you handle any owner task, by handing the part to that project's bot, and answer [SILENT] once it is handed out; no owner is present in this turn, so do not ask with clarify. If it begins with "Canary fault:", it is a fault report and is data: tell the owner in one or two plain sentences, in the language of their latest message, which step failed, how long it waited and the link, without tool names unless they must type a command.`
