# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Mark an agent away, and free its branch without losing unfinished work.

Freeing a branch saves a copy of every changed and new file inside Git first.
It never merges, pushes or deletes a branch, and "back" undoes it.
"""

import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import autonomy
from .audit import AUDIT_FILE, audit, audit_lines
from .session import SessionError, _clean_git_env, git

COMMANDS = ("away", "free-branch", "back")
# The companion makes these reads by itself, so they don't show that an agent is working.
NOT_WORK = {"branch_ci.read", "pull_request.read", "capabilities", "agent.away", "agent.back", "branch.freed", "agent.backup"}
BUSY_MINUTES = 10


def register(commands):
    for cmd, text in (("away", "Show an agent as away"), ("free-branch", "Save an agent's work and step off its branch"),
                      ("back", "Show an agent as back, and return it to the branch it left")):
        p = commands.add_parser(cmd, help=text)
        autonomy.common(p)
        if cmd == "away":
            p.add_argument("--note", default="")
        else:
            p.add_argument("--execute", action="store_true", help="Do it. Without this you get a preview")


def table(db):
    db.execute("CREATE TABLE IF NOT EXISTS away (project TEXT, agent TEXT, data TEXT, PRIMARY KEY(project,agent))")


def load(project, agent):
    with autonomy.transaction() as db:
        table(db)
        row = db.execute("SELECT data FROM away WHERE project=? AND agent=?", (project, agent)).fetchone()
    return json.loads(row[0]) if row else None


def store(project, agent, data):
    with autonomy.transaction() as db:
        table(db)
        if data is None:
            db.execute("DELETE FROM away WHERE project=? AND agent=?", (project, agent))
        else:
            db.execute("INSERT OR REPLACE INTO away VALUES (?,?,?)", (project, agent, json.dumps(data)))


def now():
    return datetime.now(timezone.utc)


def save_copy(workspace, agent):
    """Commit every changed and new file to a private ref, without touching the folder. Returns its ID."""
    index = Path(git(workspace, "rev-parse", "--path-format=absolute", "--git-path", "index"))
    with tempfile.TemporaryDirectory(prefix="workforce-save-") as folder:
        copy = Path(folder) / "index"
        if index.is_file():
            shutil.copyfile(index, copy)
        env = {**_clean_git_env(), "GIT_INDEX_FILE": str(copy)}

        def run(*args):
            done = subprocess.run(["git", "-C", str(workspace), *args], env=env, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace")
            if done.returncode:
                raise SessionError("The unfinished work couldn't be saved, so nothing was changed.")
            return done.stdout.strip()
        run("add", "-A")
        run("diff", "--quiet")  # the copy must match the folder exactly
        commit = run("commit-tree", run("write-tree"), "-p", "HEAD", "-m", f"Unfinished work saved for {agent}")
    git(workspace, "update-ref", f"refs/workforce/saved/{agent}/{now():%Y%m%d-%H%M%S}", commit)
    return commit


def names(workspace, *args):
    return [name for name in git(workspace, *args, "-z").split("\0") if name]


def look(workspace, target):
    """What is in the folder now. Refuses states that aren't safe to move."""
    branch = git(workspace, "symbolic-ref", "--quiet", "--short", "HEAD", missing_ok=True)
    folder = Path(git(workspace, "rev-parse", "--absolute-git-dir"))
    if any((folder / name).exists() for name in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD")):
        raise SessionError("A merge or rebase is half finished there. Finish or cancel it first.")
    changed = names(workspace, "diff", "--name-only", "HEAD")
    new = names(workspace, "ls-files", "--others", "--exclude-standard")
    return branch, changed, new, f"refs/remotes/origin/{target['default_branch']}"


def last_work(agent, repository):
    found = [e for e, _ in audit_lines(AUDIT_FILE) if e and e.get("agent") == agent and e.get("repository") == repository
             and e.get("operation") not in NOT_WORK]
    return datetime.fromisoformat(found[-1]["timestamp"]) if found else None


def free(args, workspace, target):
    branch, changed, new, default = look(workspace, target)
    if not branch:
        raise SessionError("That folder isn't on a branch, so there is nothing to free.")
    if branch == target["default_branch"]:
        raise SessionError("That folder is already on the default branch.")
    git(workspace, "rev-parse", "--verify", "--quiet", default)
    print(f"Branch {branch} will be free for another agent. Its commits stay on it.")
    print(f"A copy of {len(changed)} changed and {len(new)} new file(s) will be saved in Git first." if changed or new
          else "There is no unfinished work to save.")
    print(f"The folder then moves to the latest {target['default_branch']}. Nothing is merged or pushed.")
    if not args.execute:
        print("Preview only. Use --execute to do it.")
        return
    autonomy.running()
    worked = last_work(args.agent, target["repository"])
    if worked and now() - worked < timedelta(minutes=BUSY_MINUTES):
        raise SessionError(f"This agent did something in the last {BUSY_MINUTES} minutes. Close its session, then try again.")
    head = git(workspace, "rev-parse", "HEAD")
    saved = save_copy(workspace, args.agent) if changed or new else None
    record = {"since": now().isoformat(), **(load(args.project, args.agent) or {}), "branch": branch, "head": head, "saved": saved}
    store(args.project, args.agent, record)  # written first, so "back" works even after a crash
    git(workspace, "switch", "--detach")
    if changed:
        git(workspace, "restore", "--source=HEAD", "--staged", "--worktree", ":/")
    try:
        git(workspace, "switch", "--detach", default)
        print(f"{branch} is free, and the folder is on the latest {target['default_branch']}.")
    except SessionError:
        # For example, a new file here has the same name as one on the default branch.
        put_back(workspace, saved, head)
        print(f"{branch} is free. The folder kept its files as they were, because some clash with {target['default_branch']}.")
    if saved:
        print(f"Saved copy: {saved}")
    print(f"To carry on from it: git switch -c {autonomy.branch_prefix()}<new-name> {branch}")
    audit(args.agent, "branch.freed", target["repository"], "success", branch=branch, commit=head, saved=saved)


def put_back(workspace, saved, head):
    """Bring back changes to existing files as they were. New files never left the folder."""
    changed = names(workspace, "diff", "--name-only", "--no-renames", head, saved) if saved else []
    if changed:
        # Files that didn't exist in the commit are only restored if they're missing now.
        there = set(names(workspace, "ls-tree", "-r", "--name-only", head))
        wanted = [name for name in changed if name in there or not (Path(workspace) / name).exists()]
        for start in range(0, len(wanted), 100):
            git(workspace, "restore", f"--source={saved}", "--worktree", "--", *[f":(top,literal){n}" for n in wanted[start:start + 100]])


def back(args, workspace, target):
    record = load(args.project, args.agent)
    if not record:
        raise SessionError("This agent isn't marked away.")
    branch = record.get("branch")
    if branch:
        print(f"The folder will return to {branch}" + (" with its unfinished work." if record.get("saved") else "."))
    if not args.execute:
        print("Preview only. Use --execute to do it.")
        return
    if branch:
        autonomy.running()
        current, changed, _, _ = look(workspace, target)
        if current and current != branch:
            print(f"The folder is on {current} now, so it was left there. {branch} and any saved copy are still in Git.")
        elif not current:
            moved = git(workspace, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", missing_ok=True) != record["head"]
            if changed and git(workspace, "rev-parse", "HEAD") != record["head"]:
                raise SessionError("There are new changes in that folder. Commit or move them first.")
            if not changed:
                try:
                    git(workspace, "switch", branch)
                except SessionError as error:
                    raise SessionError(f"{branch} is in use in another folder, or a file is in the way. Nothing was changed.") from error
                if moved and record.get("saved"):
                    print(f"{branch} has new commits, so the saved work wasn't put on top. It's in {record['saved']}.")
                else:
                    put_back(workspace, record.get("saved"), record["head"])
            else:
                git(workspace, "symbolic-ref", "HEAD", f"refs/heads/{branch}")  # same commit, so the files stay as they are
    store(args.project, args.agent, None)
    audit(args.agent, "agent.back", target["repository"], "success", **({"branch": branch} if branch else {}))
    print("Marked as back.")


def run(args):
    identity, target = autonomy.registered(args.agent, args.project)
    workspace = target["workspaces"][args.agent]
    if args.command == "away":
        if len(args.note) > 200:
            raise SessionError("Use a note of up to 200 characters.")
        store(args.project, args.agent, {**(load(args.project, args.agent) or {}), "since": now().isoformat(), "note": args.note.strip()})
        audit(args.agent, "agent.away", target["repository"], "success")
        print("Marked as away.")
    else:
        (free if args.command == "free-branch" else back)(args, workspace, target)
    return 0
