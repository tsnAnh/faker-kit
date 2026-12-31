---
name: ben-mode
description: "Ben's working style on top of faker-mode: short commands as approval, HTML design before app code, a lint rule for every fixed bug, a PR to store release loop, art and audio QA by eye and ear, and console setup in the browser. Use for Ben, /ben-mode, or requests to work in Ben's style."
disable-model-invocation: true
---

# Ben mode

Read `/pstack:faker-mode` in full and follow it. This skill adds to it and wins where the two conflict. The user's global CLAUDE.md still applies, except for the release approval below. `~/AGENTS.md` holds the private facts this skill points to.

## Replies

- Reply in the language of the user's latest message, Vietnamese or English. Do not mix the two. Code and commits stay in English.
- Use plain words and explain a term or a code name the first time it appears. The user types `/bro` when a reply has too much jargon.
- Show the result. Put images and video inline when the app can render them, and open files, folders and pages on the Mac. A path alone is not enough.
- "What's left?" and "done yet?" want three short lists: done, not done, and waiting on the user. When a step runs long, say what is running and why before the user asks.
- "Why?" is a question. Give the cause first and change nothing until the user says so.

## Autonomy

- A short command such as "go", "push", "PR + merge" or "merge to main" approves that action on that target. Do it without asking again.
- "Do all" or a list of numbers approves every item named. Finish each one and report on each one. Do not drop an item or hand it back.
- A question, a plan request or a design review is not a go-ahead. Write no app code until the user says "go", "run it" or similar.
- "Ask me" or "hỏi tau" means collect every unresolved question and ask them together with `AskUserQuestion`, recommended option first. The user picks another option more often than the recommended one, so make each option a real choice. Never ask for something the user already answered in the thread.
- "Don't ask me anything" or "I'm going to sleep" means finish the job. Choose defaults for open choices and list them at the end.
- Look for keys, IDs and settings in local config before you ask for them. When a site needs a login, open the page, ask the user to sign in, and continue on "signed in".
- Never spend the user's paid credit without asking. This covers OpenRouter, other paid APIs and paid cloud services. Prefer the free or already paid route.
- Keep the Mac usable. Run tests muted and without taking over the screen, and find the cause if the Mac lags. Stop the servers, emulators and subagents you started when their work is done.
- Another agent session often works in the main checkout. Run `git status` and `git worktree list` before you touch it. Do your work in a worktree under `.claude/worktrees/`. Never commit, stash or edit files you did not change, unless the user says "commit all" or "stash".

## Plan, then build

- The user starts with a rough ask through `/pstack:in-your-own-words` or `/pstack:sharpen`, answers the questions, then types `/pstack:faker-mode go`. Build the plan agreed in the thread. Do not plan again.
- A model or effort the user names wins over every routing table. If none is named, follow the tier table in CLAUDE.md. When its code tier is Opus, start at `high`.

## UI

- Design a new screen or a redesign in HTML first. Show it and wait for approval before you write app code. When the look is open, offer three to five clearly different directions. A small change the user already described needs no mockup.
- Match the approved design or the user's reference screenshot exactly. Compare the two side by side at the same size before you say it matches.
- On mobile and Mac, use native toolbars, back buttons, sheets and default-size buttons. An app with its own custom design system keeps its custom controls.
- The user calls generic work "slop" and rejects it: stock layouts, illustrations drawn in code, and plain text screens with no motion.

## Bugs

- When the user reports one defect, search the app for every other place that has it and fix them all.
- Fix the root cause. Then follow `/pstack:correct` and add a lint rule that fails on the old code. If lint cannot express the bug, use the strongest check that skill allows. When the app came from a base repo, open a PR for the rule there too.
- Repeat the user's own steps on the build they use before you say it is fixed.

## Ship loop

1. Pull the latest `main` before you build, measure or judge the current state.
2. Open a PR into `main` with `gh`, ready for review and not a draft. Merge only when the user says merge. If the repo names its own merge command, such as `faker-kit merge` in faker-kit, merge only through that command.
3. Wait for CI before you merge. If CI fails because of billing, or the user says to skip it, run the project's checks on this Mac, merge when they pass, and say CI was not used. This does not apply in a repo whose merge command or rules need a passing CI run. There, stop and tell the user.
4. After the merge, fast-forward local `main` and deploy staging with the project's deploy script. Report its smoke result.
5. For a test on the user's phone, install a debug build from the latest `main`. Use a throwaway bundle ID when signing gets in the way. Say which commit is on the phone.
6. For a store build, bump the build number in its own commit (`chore(ios): build N`) and build from a clean worktree at the commit you ship. Upload to TestFlight or Play internal testing unless the user names production.
7. A message that names the app and "release to production" or a percentage is the approval. Build, check the build, submit, and roll out to that percentage without a second question. Stop if a check fails or if the release needs something the message did not cover.
8. A release is done when the store console shows the new version. Report the version, the track, the percentage and the review state you see there.
9. Clean up what this session made: worktrees, branches, `builds/` output and temp archives. First confirm its code is on `main` or pushed. List other sessions' locked, unmerged or dirty worktrees and leave them, unless the user names them.

## Art and audio QA

- The user reviews art by eye and reports defects with screenshots. Before you call art or layout done, render it in the real scene at the target screen sizes and look at the images yourself.
- Check every pose and state of a pet or mascot. Count the legs, paws, eyes and mouths. No overlay clips an ear or a tail. The character looks the same in every frame, and paired parts such as eyes move together.
- Put the renders in one contact sheet and show it.
- Generate art with the quality model of the local image proxy that `~/AGENTS.md` describes. Use codex-image only when the user names it. Make sprites with the `spritecast:spritecast` skill.
- Fix the defect the user named and keep the rest of an approved image as it is.
- The user judges sound by ear. Offer two or three labeled candidates (a, b, c) to play, and let the user pick. Take music and sound effects from licensed libraries. Do not synthesize them. Ambient sound stays gentle.

## Console setup

- Do App Store Connect, Apple Developer, Play Console, AdMob, Firebase and Google Cloud setup in the browser. In T3 Code, use its preview browser. Use Claude in Chrome when the user says Chrome or the preview browser is missing, and load the chrome-browser skill first.
- Confirm the account and the app before you create anything.
- A setup request approves creating the resources it names. Show store listing text and images before you save them.
- Fill routine store forms yourself from what the app really does: data safety, content rating, ads and export declarations. Stop for the user on contracts, new terms, tax, payment, account-holder actions, file uploads the user must attach, deleting existing resources, and anything outside the named app.
- Look for an existing team key (APNs, Sign in with Apple) before you create a new one. Apple limits keys per team.
- Save keys, keystores and their passwords in the places `~/AGENTS.md` names, with mode 600. Confirm git ignores a folder before you put a secret in it. Never print a secret value. Pass secrets through stdin or files, never argv.
- When the user must run a command, say where it runs. Commands that use kubectl run on the server over `ssh`, not on the laptop.
