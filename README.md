<!--
Copyright (c) 2026 Ryan Ven
SPDX-License-Identifier: Apache-2.0
-->

# Workforce

**Let AI coding agents work on GitHub within limits you set.**

I run a few AI coding agents side by side on the same projects. Each one has its own GitHub identity, its own copy of the code and a short list of things it can do alone. Anything bigger waits for me. Workforce is the command-line tool and small desktop companion I built to manage that.

> [!NOTE]
> I'm sharing this as a look at my own workflow. It isn't actively updated, and I don't monitor issues or pull requests. It's Apache 2.0 licensed, so please fork it, take the parts you like and make it yours.

<p align="center">
  <img src="docs/companion-light.jpg" alt="The open companion in light mode, with things that need a decision first and one line per agent" width="300">
  <img src="docs/companion-dark.jpg" alt="The same panel in dark mode" width="300">
</p>

## Try the demo

You need Python 3.12 or later and Git. The demo uses made-up agents in a temporary folder and can't reach GitHub.

```sh
git clone https://github.com/OranjSvensk/workforce
cd workforce
pip install ".[window]"
workforce demo
```

On Windows this puts a small pill in the corner of your screen, on top of other windows. Click it to open the panel, drag it anywhere, or use the pin to stop it staying on top. It steps aside when something is full screen. On Linux and macOS the same page opens in your browser. Add `--browser` to use the browser on Windows too.

## How it works

- **Each agent is its own GitHub App.** Commits, pull requests and comments show which agent made them. Every action gets a short-lived token limited to one repository and the few permissions it needs.
- **Agents work apart.** Each has its own Git worktree and can only push branches under one prefix, such as `agent/`. Nothing here can merge, force-push or push to the default branch.
- **Writes are previewed.** A command shows what it would do until you add `--execute`.
- **Bigger steps need a grant.** I approve one action on one target for a few hours, with Windows Hello.
- **Tasks have owners.** Agents claim the files they're working on, and a push that overlaps someone else's task is refused.
- **Everything is logged,** including why something failed. The log also decides which branches belong to which agent.
- **One button pauses everyone.** Resuming needs Windows Hello.
- **I can see each plan's usage,** and an agent that runs out shows when it's back. I can free its branch safely and hand its tasks to someone else.
- **I can chat with each agent,** or ask all of them at once, from the companion. It runs their official app (Claude Code, Codex or Antigravity) with my own sign-in, and chats can read files but not change them.
- **Agents can draft posts for me.** I read the exact text in the companion and approve each one before it goes out under my name.

## Commands

| To do this | Use |
|---|---|
| Set up | `init`, `onboard`, `auth`, `configure-git`, `status` |
| Share work | `task-claim`, `task-status`, `review-request`, `handoff`, `team-status` |
| Move code | `fetch`, `push`, `draft-pr`, `pr-ready` |
| Read and discuss | `pr-read`, `pr-diff`, `issue-read`, `issue-comment`, `review-submit` |
| Check CI | `ci`, `pr`, `ci-inspect`, `ci-log`, `ci-rerun` |
| Stay in control | `authorize`, `revoke`, `grants`, `pause`, `resume`, `audit`, `companion` |

Run `workforce --help` for the full list, or `workforce <command> --help` for one command.

## Set it up for real

The [setup guide](docs/setup.md) covers creating the GitHub Apps, the worktrees and `workforce.json`.

## Know the limits

- **This guards against mistakes, not a hostile program.** Agents usually run under your own user account, so one that ignores its rules could read the App keys or edit the log. Use separate accounts or a sandbox if you need a hard wall.
- **Owner approvals are Windows-only.** Elsewhere, `authorize`, `resume` and posting as yourself are refused, because there is no prompt that an agent couldn't answer.
- **The secret check catches common formats only.** Still read what gets posted.
- **Repositories must belong to a GitHub organization or account where you can install Apps.**

## License

[Apache License 2.0](LICENSE). Copyright (c) 2026 Ryan Ven (OranjSvensk https://github.com/OranjSvensk).

Releases distributed before this license change retain their original MIT terms. Separately licensed third-party materials retain their own licenses.
