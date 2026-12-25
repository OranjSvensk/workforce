# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Try the companion with made-up agents. Nothing here can reach GitHub."""

import json
import os
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .chat import ROOM, Chats
from .usage import EFFORTS, Usage, offer, row

DEMO_REPOSITORY = "example/orchard"
AGENTS = {"ada": ("Ada Birch", "#16852B", "acorn"), "basil": ("Basil Elm", "#BD7851", "ash"),
          "clover": ("Clover Pine", "#527AC7", "grove")}


def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "-c", "commit.gpgsign=false",
                    "-C", str(folder), *args], check=True, capture_output=True, stdin=subprocess.DEVNULL)


def build(home):
    """Write a small, complete home folder: a repository, tasks, history and two drafts."""
    logs, main = home / "logs", home / "repos" / "orchard"
    logs.mkdir()
    main.mkdir(parents=True)
    git(main, "init", "-b", "main")
    git(main, "remote", "add", "origin", f"https://github.com/{DEMO_REPOSITORY}")
    git(main, "config", "extensions.worktreeConfig", "true")
    for key, value in (("user.name", "Demo"), ("user.email", "demo@example.com")):
        git(main, "config", key, value)
    (main / "README.md").write_text("# Orchard\n", encoding="utf-8")
    git(main, "add", ".")
    git(main, "commit", "-m", "Planted the first tree")
    git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    branches = {"ada": "agent/leaf-icons", "basil": "agent/faster-search", "clover": "agent/harvest-rules"}
    workspaces = {}
    for agent, branch in branches.items():
        workspaces[agent] = str(home / "repos" / f"orchard-{agent}")
        git(main, "worktree", "add", "-b", branch, workspaces[agent])
    Path(workspaces["ada"], "icons.svg").write_text("<svg/>\n", encoding="utf-8")
    git(workspaces["basil"], "commit", "--allow-empty", "-m", "Made search faster")
    registry = {
        "organization": "example", "owner": {"name": "You", "github_username": "you"},
        "agents": {k: {"name": n, "provider": "Demo", "chat": "claude", "github_handle": f"demo-{k}[bot]", "color": c, "symbol": s}
                   for k, (n, c, s) in AGENTS.items()},
        "projects": {"orchard": {"repository": DEMO_REPOSITORY, "default_branch": "main", "primary_workspace": str(main),
                                 "workspaces": workspaces, "owner_posts": {"enabled": True}}},
        "policy": {"autonomous_agents": list(AGENTS), "allow_owner_posts": True}}
    (home / "workforce.json").write_text(json.dumps(registry, indent=2), encoding="utf-8")

    now = datetime.now(timezone.utc)

    def entry(minutes, agent, operation, status, **extra):
        return json.dumps({"timestamp": (now - timedelta(minutes=minutes)).isoformat(), "agent": agent,
                           "operation": operation, "repository": DEMO_REPOSITORY, "status": status, **extra})
    (logs / "audit.jsonl").write_text("\n".join([
        entry(300, "clover", "issue.create", "success", number=11), entry(190, "ada", "pr-ready", "success", number=14),
        entry(42, "basil", "pr.comment", "unconfirmed", number=12), entry(6, "ada", "git.push", "success", branch=branches["ada"]),
        entry(2, "basil", "issue.read", "success", number=9)]) + "\n", encoding="utf-8")

    # These write to the home folder named in WORKFORCE_HOME, which run_demo has already set.
    from . import autonomy, owner_post, team
    tasks = [("leaf-icons", "ada", "active", "Drawing the last three icons", ["assets/icons"]),
             ("faster-search", "basil", "active", "Index built, measuring it now", ["src/search"]),
             ("harvest-rules", "clover", "blocked", "Should unripe fruit count towards the total?", ["src/harvest"])]
    with autonomy.transaction() as db:
        team.rows(db, "orchard")  # creates the table
        for name, owner, state, note, areas in tasks:
            db.execute("INSERT INTO tasks VALUES (?,?,?)", ("orchard", name, json.dumps(
                dict(id=name, owner=owner, areas=areas, reviewer=None, state=state, note=note, history=[]))))
    draft = dict(project="orchard", repository=DEMO_REPOSITORY, agent="basil", kind="issue-comment", number=9, reply_to=None,
                 title=None, body="Thanks for the clear report! Search should feel much quicker in the next version.")
    owner_post.save({**draft, "digest": owner_post.digest_of(draft)})


def demo_hub(home):
    from .server import Hub, now

    class DemoHub(Hub):
        """Answers the buttons that would reach GitHub or Windows Hello with made-up results."""

        def set_paused(self, pause):
            marker = self.home / "logs" / "PAUSED"
            marker.touch() if pause else marker.unlink(missing_ok=True)

        def check_github(self, project):
            good = {"result": "success", "checked_at": now()}
            self.save(lambda data: data.update(checks={project: {"master": good, "prs": {
                "14": {**good, "title": "Added the new leaf icons", "state": "open"}}}}))
            return {"checked": 2, "failed": 0, "reason": None}

    hub = DemoHub(home)
    hub.owner = DemoOwner()
    hub.chats = DemoChats(home, hub.registry)
    hub.usage = DemoUsage(lambda app: [row("5 hours", 35, None), row("Week", 60, None)])
    return hub


class DemoChats(Chats):
    """Answers without starting any agent."""

    def view(self, project, agent):
        return {**super().view(project, agent), "problem": None}

    def _run(self, turn, key, app, workspace, thread, prompt):
        time.sleep(1)
        if key[1] == ROOM:
            return json.dumps({"result": f"(demo) {AGENTS[turn['speaker']][0]} would answer here."}), 0
        return json.dumps({"session_id": "demo", "result": "This is the demo, so nobody read that. With a real setup, "
                           "I'd answer here using your own plan."}), 0


class DemoUsage(Usage):
    def models(self, identity):
        return [offer("", "Default model", EFFORTS[1:]), offer("big", "Big 2", EFFORTS[1:]), offer("quick", "Quick 2", EFFORTS[1:4]),
                offer("big-1", "Big 1", more=True)]


class DemoOwner:
    signed_in = False

    def status(self, project):
        return {"state": "signed_in" if self.signed_in else "signed_out", "code": None, "error": None,
                "login": "you (demo)" if self.signed_in else None}

    def sign_in(self, project):
        self.signed_in = True

    def sign_out(self):
        self.signed_in = False

    def _finish(self, project, digest, state):
        from .owner_post import move
        move(project, digest, "waiting", state)

    def post(self, project, digest):
        self._finish(project, digest, "posted")
        return None, "Demo: Windows Hello would ask you now, then this would be posted."

    def decline(self, project, digest):
        self._finish(project, digest, "declined")


def run_demo(port, browser):
    """Start again in a fresh process, so it can only ever see the temporary home folder."""
    from .server import command
    with tempfile.TemporaryDirectory(prefix="workforce-demo-", ignore_cleanup_errors=True) as folder:
        flags = ["--browser"] if browser else []
        code = "import sys; from workforce.demo import inside; sys.exit(inside(int(sys.argv[1]), '--browser' in sys.argv))"
        try:
            return subprocess.run([command()[0], "-c", code, str(port), *flags],
                                  env={**os.environ, "WORKFORCE_HOME": folder}).returncode
        except KeyboardInterrupt:
            return 0


def inside(port, browser):
    from .auth import ROOT
    from .companion import open_companion
    if "workforce-demo-" not in ROOT.name:
        raise SystemExit("The demo only runs in its own temporary folder.")
    build(ROOT)
    return open_companion(port, browser, demo_hub(ROOT))
