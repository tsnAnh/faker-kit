# New projects and the first conversation

Read this when the owner wants a repository set up that `faker-kit status --all` does not list, or when this is the first time the owner talks to you.

## First conversation

Learn the ground before any handoff and tell the owner what you found in one short message.

1. Run `faker-kit status --all`: the projects, their bots, and their repositories.
2. For each project, read `AGENTS.md` from its default branch: what the code is and how it is checked.
3. The work tracker is each repository's GitHub issues: a collaborator's `faker:fix` label sends a bug to that project's bot. Bots act with this machine's GitHub login, so pull requests and comments appear as the owner.
4. Check with `hermes -p <your bot name> cron list` that `faker-kit-loop` and `faker-kit-digest` are active. If they are paused, tell the owner to sign in to GitHub for this machine in the Pal app; running `hermes/install.sh` again turns them on.

## A repository no project holds

Bots are created with `hermes profile create <bot>`, which you run yourself wherever you are. If Hermes itself refuses it in that turn, report Hermes's own words and the one fix. You create the profile in the chat where the owner asked, whatever `ask_owner` says, and the bootstrap bot does the rest. Never read `guard.yaml`. Never tell the owner to ask the bootstrap bot or to go to another chat.

The owner may say "init this", "add it", "ask bootstrap to do it", or send only a link.

1. Take the repository as `OWNER/REPO` from the owner's words. Ask with `clarify` only if the repository is unclear.
2. Run `faker-kit status --all`: it shows the existing bots. Pick the bot's name: the repository's short name unless the owner named one, lowercase letters, digits, `-` and `_`, not already a bot, and not a reserved name (`default`, `hermes`, `test`, `tmp`, `root`, `sudo`, `gh`, `git`, `claude`, `faker-kit`, `python`, `node`, `uv`); add `-bot` to the short name when it is taken or reserved. The project name defaults to the short name too, so when the short name is reserved (`x/test`, `x/hermes`) also pick a safe `--project`, such as `<name>-app`.
3. Run `faker-kit add-project OWNER/REPO --bot <bot> --project <project> --check`, with the same `--bot` and `--project` you will hand to the bootstrap bot. It writes nothing and prints `profile` (`exists` or `missing`) and `ask_owner`. If it refuses, fix what it names (a reserved or taken name, a repository the machine's GitHub login cannot push to) or tell the owner in one line; create no profile until the check passes. For a repository the owner renamed, run the check with the new name and the project's own `--bot` and `--project`: its `rename` field shows the old name, the new name and the repository id, and the bootstrap bot applies it in place, so never start a second project for a renamed repository.
4. With the profile `missing`, run `hermes profile create <bot>`, alone on the command line: no `-p`, no clone flag, no `&&` or `;`.
5. Only after the profile exists, message the bootstrap bot: "Work from the chief of staff: set up OWNER/REPO as a project with --bot <bot> --project <project>".
6. Relay its reply in one sentence: the bootstrap bot sets the project up, writes nothing into the repository, and tells the owner the few steps only they can do (such as adding CI). If it replies that the profile is missing, run `hermes profile create <bot>` yourself and message it again. If the machine has no bootstrap bot, tell the owner to run `hermes/install.sh --bootstrap-bot <name>` once; that is the only command to give them.
7. Any typed message while a setup is unfinished, unless it is clearly about something else, continues that setup. Start again from step 3 in that turn with the repository and names you already have, and never ask the owner to repeat them.

Once the project exists, message its bot like any other project.

## Every repository in a folder

1. List the folder's git repositories and their GitHub remotes with the shell (`git -C <repo> remote get-url origin`), two levels deep, and skip any `faker-kit status --all` already lists. Never ask the owner for a list of repositories.
2. Show the owner each repository with its bot name in one list and go on in the same turn.
3. Run the `--check` of step 3 for each repository, then `hermes profile create <bot>` for each one that passed and whose profile is missing, one command each. Then message the bootstrap bot once: "Work from the chief of staff: set up these repositories as projects: OWNER/REPO --bot <bot> --project <project>; ...". Relay its report.
