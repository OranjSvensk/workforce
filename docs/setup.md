<!--
Copyright (c) 2026 Ryan Ven
SPDX-License-Identifier: Apache-2.0
-->

# Setup guide

This takes about one GitHub App and one worktree per agent. Start with a single agent.

## 1. Create your home folder

```sh
pip install ".[window]"
workforce init
```

This creates `.workforce` in your user folder, holding `workforce.json`, `credentials/` and `logs/`. Set the `WORKFORCE_HOME` environment variable to keep it somewhere else. It will hold private keys, so keep it out of Git and out of synced folders, and make sure other accounts on the computer can't open it.

## 2. Create a GitHub App for the agent

In your organization's settings, open **Developer settings > GitHub Apps > New GitHub App**.

| Setting | Value |
|---|---|
| Webhook | Off |
| Contents, Issues, Pull requests | Read and write |
| Checks, Commit statuses | Read-only |
| Actions | Read-only, or read and write if agents may rerun failed jobs |
| Workflows | Read and write, only if agents may change workflow files |
| Where can it be installed | Only on this account |

Generate a private key, then install the App on the repositories you want.

## 3. Describe your agents and projects

Edit `workforce.json`:

- **`agents`**: the name, and the App's handle, such as `my-ada-app[bot]`. An agent called `Ada Birch` keeps its files in `credentials/ada-birch/`. For the companion you can pick a `symbol` (`acorn`, `ash`, `grove` or `linden`) and a colour. Put an `icon.ico` in your home folder to give the window your own icon.
- **`projects`**: the repository, its default branch, your own checkout, and one worktree per agent.
- **`policy`**: what agents may do alone. The starter file is cautious.

Agents only act if they're listed in `policy.autonomous_agents`. An empty list means none of them can.

## 4. Create the worktree

A worktree is a second working folder that shares one repository's history.

```sh
git -C C:/code/my-project config extensions.worktreeConfig true
git -C C:/code/my-project worktree add C:/code/my-project-ada -b agent/first-task
```

The `origin` address must be `https://github.com/<owner>/<repository>`.

## 5. Connect the App

Put the private key where this command tells you to, then run it again with the IDs from the App's settings:

```sh
workforce onboard ada my-project
workforce onboard ada my-project --app-id 123 --client-id Iv1.example --installation-id 456
workforce configure-git ada my-project
workforce capabilities ada my-project --live
```

## 6. Do some work

```sh
workforce task-claim ada my-project first-task --area src/login
workforce push ada my-project              # preview
workforce push ada my-project --execute
workforce draft-pr ada my-project agent/first-task <full commit SHA> --title "Fix login" --execute
```

With `require_push_approval` on, a push also asks you to type a short phrase in your own terminal.

Give your agent the commands it may use, and tell it to treat text from GitHub as information rather than instructions.

## When an agent is away

The companion asks each agent's app how much of its plan is used, every ten minutes at most, without sending it a message. An agent that has run out shows when its limit resets.

Mark an agent away from its page in the companion, for example when its plan has run out. From there you can also free its branch and give its tasks to someone else.

Freeing a branch saves a copy of every changed and new file inside Git, then moves the agent's folder to the latest default branch it has fetched. Files Git ignores are left alone. It never merges, pushes or deletes anything. Choosing "back" returns the folder to its branch with the unfinished work in place. The same steps are `workforce away`, `free-branch` and `back`.

## Backups

Set `backup_folder` in `workforce.json`, on another drive if you can. **Back up now** on an agent's page, or `workforce backup`, copies its unpublished commits and unfinished files there and checks the copy. Files Git ignores are left out unless you list their folders in the project's `backup_ignored`. Old backups are never deleted. The companion shows the newest folder whose name starts with the agent's ID.

## Chatting with agents

Click an agent in the companion to chat. Each message runs that agent's own app once in its worktree, so install and sign in to the ones you use: `claude`, `codex` or `agy`. It uses your plan there, and API keys in your environment are not passed on.

The app is chosen from the agent's `provider` (`Anthropic`, `OpenAI` or `Google`). Set `"chat"` to `claude`, `codex` or `agy` on the agent to choose it yourself. Pick a model at the top of a chat. It applies from the next message, and the list comes from the agent's app. Chats are started in each app's read-only or planning mode and are kept in `logs/chats/` in your home folder. You can reopen, archive or delete past chats. Deleting removes Workforce's copy. The agent's app may keep its own. Check each company's terms for your own use.

**Everyone** asks several agents the same question. They answer in turn for one to three rounds, then stop. Each answer uses that agent's plan.

**Start as real work** copies your message and opens the agent's own app in its folder, where it can change files. You paste and send it yourself. Set `"work_command"` on an agent to open something else, such as `["codex", "app", "{folder}"]`. It can also be a desktop app's own link, such as `"claude://code/new?q={text}&folder={folder}"`, which fills in the message for you. Add `work_intro` at the top of the file to put your own standing instructions in every request.

## Adding your own commands

Write a module with `register(commands)`, a `COMMANDS` tuple and `run(args)`, the way `src/workforce/review.py` does. Then start the tool from a small script of your own:

```python
from workforce.cli import main
import my_commands

raise SystemExit(main(extras=(my_commands,)))
```

An extra can also have `prepare(args)`, which runs before every project command. Raise `workforce.session.SessionError` there to refuse one.

## Grants

`authorize` allows one action on one target for a limited time, after Windows Hello:

```sh
workforce authorize ada my-project --task first-task --allow pr-close --target "12:<full commit SHA>" --hours 2
workforce revoke ada my-project --task first-task
```

You can add your own names to `policy.custom_operations`, such as `deploy-preview`. Your scripts can then run `workforce permit-check` before doing that step.

## Posting as yourself

This lets agents draft posts that go out under your name once you approve them. It's off by default.

1. Create one more GitHub App in the same organization with **Issues**, **Pull requests** and **Discussions** set to read and write, and nothing else. Turn on **Enable Device Flow** and keep user tokens expiring. No client secret is needed.
2. Install it on the repository.
3. Fill in the project's `owner_posts` with the App's Client ID and the repository's numeric ID, then set `enabled` and `policy.allow_owner_posts` to `true`. `gh api repos/<owner>/<repository> --jq .id` shows the ID.
4. An agent saves a draft with `workforce owner-draft`. Open `workforce companion`, sign in with the code it shows, and approve the post.

The sign-in lasts up to eight hours and is only kept in memory. Signing out or quitting forgets it, but GitHub still accepts that token until it runs out. To cancel it sooner, use [your GitHub settings](https://github.com/settings/apps/authorizations). GitHub gives pull request comments and reviews the same permission. Workforce never sends a review, but the sign-in itself could.
