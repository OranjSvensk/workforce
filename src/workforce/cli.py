# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""The workforce command. Writes are previewed unless --execute is given."""

import argparse
import re
import shutil
from pathlib import Path

from . import __version__, autonomy, backup, operations, owner_post, presence, review, team
from .audit import AUDIT_FILE, audit_lines
from .auth import AGENTS, REGISTRY_AGENTS, ROOT, load_config, verify_agent_config
from .draft_pr import DraftPullError, draft_pull_request
from .fetch import FetchError, fetch_branch
from .issue import IssueError, create_issue, create_labels, read_label_file
from .onboarding import OnboardingError, onboard_agent
from .push import PushError, push_branch
from .safety import screen
from .session import (SessionError, assignment, configure_git, select_project, show_workspace,
                      verified_app_config)
from .status import PullRequestReadError, read_status

MODULES = (operations, autonomy, team, review, owner_post, presence, backup)
SHOWN_ERRORS = (DraftPullError, FetchError, IssueError, OnboardingError, PullRequestReadError, PushError, SessionError)


def show_status():
    print(f"Workforce {__version__}, home folder {ROOT}")
    if not AGENTS:
        print("No agents yet. Run 'workforce init', then edit workforce.json.")
    for agent, identity in REGISTRY_AGENTS.items():
        try:
            config, key_path = load_config(agent)
            state = "ready" if key_path.is_file() else "private key missing"
            if not config.get("git_email"):
                state += ", run configure-git"
        except FileNotFoundError:
            state = "needs onboarding"
        except (OSError, ValueError, KeyError) as error:
            state = f"configuration error ({type(error).__name__})"
        print(f"  {agent}: {identity['name']}, {state}")


def show_audit(agent, limit):
    entries = [e for e, _ in audit_lines(AUDIT_FILE) if e and agent in (None, e.get("agent"))]
    for entry in entries[-limit:]:
        parts = [entry.get(key, "unknown") for key in ("timestamp", "agent", "operation", "repository", "status")]
        if entry.get("branch"):
            parts.append(entry["branch"] + (f" @ {entry['commit'][:12]}" if entry.get("commit") else ""))
        if entry.get("reason"):
            parts.append(entry["reason"])
        print(" | ".join(parts))
    print(f"Showing {min(len(entries), limit)} of {len(entries)} entries.")


def init():
    """Create the home folder and a starter registry. Never replaces an existing one."""
    path = ROOT / "workforce.json"
    if path.exists():
        raise SessionError(f"{path} already exists. Nothing was changed.")
    for folder in ("credentials", "logs"):
        (ROOT / folder).mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).with_name("workforce.example.json"), path)
    print(f"Created {path}. Edit it, then follow docs/setup.md.")


def body_text(args):
    if not args.body_file:
        return args.body
    try:
        return Path(args.body_file).read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise SessionError("Could not read the --body-file as UTF-8 text.") from error


def build_parser(extras=()):
    parser = argparse.ArgumentParser(prog="workforce", description=__doc__)
    parser.add_argument("--version", action="version", version=f"workforce {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, text, agent=True, execute=False):
        p = commands.add_parser(name, help=text)
        if agent:
            autonomy.common(p)
        if execute:
            p.add_argument("--execute", action="store_true", help="Do it. Without this you get a preview")
        return p

    def body(p):
        group = p.add_mutually_exclusive_group()
        group.add_argument("--body", default="")
        group.add_argument("--body-file")

    add("init", "Create the home folder and a starter workforce.json", agent=False)
    add("status", "Show each agent's local setup", agent=False)
    add("auth", "Check an agent's GitHub App sign-in")
    add("workspace", "Check and show an agent's worktree")
    add("configure-git", "Give an agent's worktree its App's Git identity")
    add("ci", "Read checks on the default branch")
    add("pr", "Read a pull request and its checks").add_argument("number")
    p = add("onboard", "Show App setup steps, or save a verified App")
    p.add_argument("--app-id", type=int)
    p.add_argument("--client-id")
    p.add_argument("--installation-id", type=int)
    p.add_argument("--authorize-project", action="store_true", help="Add a repository to an existing App")
    p = add("push", "Push the agent's own feature branch", execute=True)
    p.add_argument("--draft-pr", type=int, default=0, help="Fast-forward this open draft PR instead")
    p = add("fetch", "Refresh the cached default branch", execute=True)
    p.add_argument("--pr", type=int, default=0, help="Fetch this pull request's head instead")
    p = add("draft-pr", "Open a draft PR from a pushed branch", execute=True)
    p.add_argument("branch")
    p.add_argument("commit", help="Full commit SHA")
    p.add_argument("--title", required=True)
    body(p)
    p = add("issue", "Open an issue", execute=True)
    p.add_argument("--title", required=True)
    p.add_argument("--label", action="append", default=[])
    body(p)
    p = add("labels", "Create missing labels, with the owner's approval unless the project allows it", execute=True)
    p.add_argument("--file", required=True, help='JSON list of {"name", "color", "description"}')
    p = add("audit", "Show recent activity", agent=False)
    p.add_argument("--agent", choices=AGENTS)
    p.add_argument("--limit", type=int, default=10)
    for name, text in (("companion", "Open the desktop companion"), ("serve", "Run the companion's local server"),
                       ("demo", "Try the companion with made-up agents")):
        p = add(name, text, agent=False)
        p.add_argument("--port", type=int, default=8766 if name == "demo" else 8765)
        if name != "serve":
            p.add_argument("--browser", action="store_true", help="Use the web browser instead of a window")
    for module in (*MODULES, *extras):
        module.register(commands)
    return parser


def dispatch(args, extras=()):
    cmd = args.command
    if cmd == "init":
        return init()
    if cmd == "status":
        return show_status()
    if cmd == "audit":
        if args.limit < 1:
            raise SessionError("--limit must be at least 1.")
        return show_audit(args.agent, args.limit)
    if cmd == "serve":
        from .server import serve
        return serve(args.port)
    if cmd == "companion":
        from .companion import open_companion
        return open_companion(args.port, args.browser)
    if cmd == "demo":
        from .demo import run_demo
        return run_demo(args.port, args.browser)

    if getattr(args, "project", None):
        select_project(args.project)
    screen(args)
    for module in extras:
        if hasattr(module, "prepare"):
            module.prepare(args)
    if getattr(args, "execute", False) or cmd in ("onboard", "configure-git"):
        autonomy.running()
        if cmd == "labels" and not autonomy.new_labels(args.project):
            autonomy.owner(f"Create missing labels in {args.project} as {args.agent}")
        if cmd not in ("onboard", "configure-git"):
            autonomy.registered(args.agent, args.project)
    for module in (*MODULES, *extras):
        if cmd in module.COMMANDS:
            return module.run(args)
    agent, project = args.agent, args.project
    if cmd == "auth":
        identity, target = assignment(agent, project)
        config, key_path = verified_app_config(agent, identity, target)
        verify_agent_config({**config, "repositories": [target["repository"].split("/", 1)[1]]}, key_path)
    elif cmd == "workspace":
        show_workspace(agent, project)
    elif cmd == "configure-git":
        configure_git(agent, project)
    elif cmd == "ci":
        return read_status(agent, project)
    elif cmd == "pr":
        return read_status(agent, project, args.number)
    elif cmd == "onboard":
        onboard_agent(agent, project, app_id=args.app_id, client_id=args.client_id,
                      installation_id=args.installation_id, authorize_project=args.authorize_project)
    elif cmd == "push":
        return push_branch(agent, project, args.execute, draft_pr=args.draft_pr)
    elif cmd == "fetch":
        return fetch_branch(agent, project, args.execute, args.pr)
    elif cmd == "draft-pr":
        return draft_pull_request(agent, project, args.branch, args.commit, args.title, body_text(args), args.execute)
    elif cmd == "issue":
        return create_issue(agent, project, args.title, body_text(args), args.label, args.execute)
    elif cmd == "labels":
        labels = read_label_file(args.file)
        return create_labels(agent, project, labels, args.execute)


def main(argv=None, extras=()):
    """Run one command. Each extra is a module with register(), COMMANDS and run(), like review.py.

    An extra may also have prepare(args), which sees every project command before it runs.
    """
    args = build_parser(extras).parse_args(argv)
    try:
        return dispatch(args, extras) or 0
    except KeyboardInterrupt:
        print("\n[workforce] Cancelled.")
        return 130
    except SHOWN_ERRORS as error:
        print(f"[workforce] {error}")
        return 1
    except Exception as error:
        # Other errors could hold private details, so only a known-safe API message is shown.
        text = str(error)
        safe = re.fullmatch(r"GitHub API error \d{3}: [A-Z]+ /[A-Za-z0-9/_.\-\[\]]*", text)
        print(f"[workforce] Operation failed: {text if safe else type(error).__name__}")
        return 1
