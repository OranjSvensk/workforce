# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""The companion's local server. It holds no keys and runs the CLI for every action."""

import json
import os
import re
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import work
from .auth import ROOT
from .chat import ROOM, Chats
from .companion_data import AuditLog, ready_prs, summary
from .owner_session import OwnerSession, waiting_drafts
from .usage import Usage

WEB = Path(__file__).with_name("web")
PAGES = {"/": ("companion.html", "text/html"), "/web/companion.css": ("companion.css", "text/css"),
         "/web/companion.js": ("companion.js", "text/javascript")}
GOOD = {"success", "skipped", "neutral"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ALLOWED_WHEN_PAUSED = {"/api/shutdown", "/api/companion/resume", "/api/companion/pause", "/api/companion/check",
                       "/api/companion/dismiss", "/api/companion/owner/sign-out", "/api/companion/owner/decline",
                       "/api/companion/chat/stop", "/api/companion/chat/seen"}


def command(*args):
    """A CLI command line. python.exe rather than pythonw.exe, so child commands don't flash windows."""
    python = Path(sys.executable)
    console = python.with_name("python.exe")
    return [str(console if os.name == "nt" and console.is_file() else python), "-m", "workforce", *map(str, args)]


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(workspace, *args):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    try:
        done = subprocess.run(["git", "--no-optional-locks", "-C", str(workspace), *args], env=env, timeout=10,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def worktree(path, default):
    """Branch, changed files and unpushed commits, from local Git data only."""
    branch = git(path, "symbolic-ref", "--quiet", "--short", "HEAD")
    known = f"origin/{branch}" if branch and git(path, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}") else f"origin/{default}"
    count = git(path, "rev-list", "--count", f"{known}..HEAD") if branch else ""
    return {"branch": branch or None, "detached": not branch, "unpushed": int(count) if count.isdigit() else 0,
            "dirty_count": len(git(path, "status", "--porcelain").splitlines())}


def check_result(ci):
    runs, status = ci.get("check_runs", []), ci.get("commit_status") or {}
    conclusions = [run.get("conclusion") for run in runs]
    if any(run.get("status") != "completed" for run in runs) or status.get("state") == "pending":
        return "pending"
    if status.get("state") in ("failure", "error") or any(c not in GOOD for c in conclusions):
        return "failure"
    return "success" if "success" in conclusions or status.get("state") == "success" else "none"


class Hub:
    def __init__(self, home=ROOT):
        self.home = Path(home)
        self.audit_log = AuditLog(self.home / "logs" / "audit.jsonl")
        self.owner = OwnerSession(command)
        self.usage = Usage()
        self.chats = Chats(self.home, self.registry, lambda project: self.queue(project)["tasks"])
        self._file_lock, self._pause_lock = threading.Lock(), threading.Lock()

    def registry(self):
        return json.loads((self.home / "workforce.json").read_text(encoding="utf-8-sig"))

    def projects(self):
        return [name for name, target in self.registry().get("projects", {}).items()
                if target.get("workspaces") and target.get("enabled", True) is not False]

    # Saved check results and dismissed items ---------------------------------
    def saved(self):
        try:
            return json.loads((self.home / "logs" / "companion.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, change):
        with self._file_lock:
            data = self.saved()
            change(data)
            path = self.home / "logs" / "companion.json"
            path.parent.mkdir(exist_ok=True)
            staged = path.with_suffix(".tmp")
            staged.write_text(json.dumps(data), encoding="utf-8")
            staged.replace(path)

    # What the page shows -----------------------------------------------------
    def queue(self, project):
        import sqlite3
        found = {"paused": (self.home / "logs" / "PAUSED").exists(), "tasks": []}
        path = self.home / "logs" / "workforce-state.sqlite3"
        if path.is_file():
            try:
                db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
                try:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone():
                        rows = db.execute("SELECT data FROM tasks WHERE project=? ORDER BY id", (project,))
                        found["tasks"] = [t for t in (json.loads(row[0]) for row in rows) if t["state"] != "done"]
                finally:
                    db.close()
            except (sqlite3.Error, ValueError, KeyError):
                found["error"] = "The task queue can't be read right now."
        return found

    def away(self, project):
        import sqlite3
        path = self.home / "logs" / "workforce-state.sqlite3"
        if not path.is_file():
            return {}
        try:
            db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
            try:
                return {agent: json.loads(data) for agent, data in
                        db.execute("SELECT agent, data FROM away WHERE project=?", (project,))}
            finally:
                db.close()
        except (sqlite3.Error, ValueError):
            return {}  # nobody has been marked away yet

    def view(self, project):
        registry, saved = self.registry(), self.saved()
        target, agents = registry["projects"][project], registry["agents"]
        default = target["default_branch"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            trees = dict(zip(target["workspaces"], pool.map(lambda p: worktree(p, default), target["workspaces"].values())))
        away = self.away(project)
        state = {"project": project, "projects": self.projects(), "repository": target["repository"],
                 "default_branch": default, "coordination": self.queue(project),
                 "ci": saved.get("checks", {}).get(project, {}),
                 "desks": [{"id": a, "name": agents[a]["name"], "color": agents[a].get("color", "#888888"),
                            "away": away.get(a), **trees[a]}
                           for a in target["workspaces"] if a in agents]}
        found = summary(state, self.audit_log.entries(), saved.get("dismissed", []),
                        drafts=waiting_drafts(self.home, project))
        for agent in found["agents"]:
            agent["symbol"] = agents[agent["id"]].get("symbol")
            backup = self.backup(agent["id"], registry)
            agent["backup"] = {"path": str(backup), "at": datetime.fromtimestamp(backup.stat().st_mtime, timezone.utc).isoformat()} if backup else None
            agent["usage"] = self.usage.of(agents[agent["id"]], self.chats.model(project, agent["id"]))
            if agent["usage"] and agent["usage"]["out"]:
                agent["active"] = False
            newest = self.chats.newest(project, agent["id"])
            agent["new_reply"] = bool(newest and newest > saved.get("seen", {}).get(f"{project}--{agent['id']}", ""))
        enabled = (registry.get("policy", {}).get("allow_owner_posts") is True
                   and (target.get("owner_posts") or {}).get("enabled") is True)
        newest = self.chats.newest(project, ROOM)
        found["room_reply"] = bool(newest and newest > saved.get("seen", {}).get(f"{project}--{ROOM}", ""))
        return {**found, "owner": {"enabled": enabled, **self.owner.status(project)}}

    # What the buttons do -----------------------------------------------------
    def run(self, *args, timeout=90):
        try:
            done = subprocess.run(command(*args), capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                                  errors="replace", stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return False, "Workforce could not run."
        return done.returncode == 0, done.stdout.strip()

    @staticmethod
    def last_line(output):
        return (output.splitlines() or ["Workforce gave no answer."])[-1].replace("[workforce] ", "")

    def set_paused(self, pause):
        """Pause at once, or resume through the CLI, which asks for Windows Hello."""
        if not self._pause_lock.acquire(blocking=False):
            return "Already waiting for an answer."
        try:
            ok, output = self.run("pause" if pause else "resume", timeout=120)
        finally:
            self._pause_lock.release()
        return None if ok else self.last_line(output)

    def read(self, kind, agent, project, number=None):
        ok, output = self.run(kind, agent, project, *([number] if number else []))
        try:
            return (json.loads(output[output.index("{"):]), None) if ok else (None, self.last_line(output))
        except ValueError:
            return None, "Workforce gave an answer that couldn't be read."

    def check_github(self, project):
        """Read the default branch and each PR waiting for the owner. Reads only."""
        target = self.registry()["projects"][project]
        known = self.saved().get("checks", {}).get(project, {}).get("prs", {})
        waiting = ready_prs(self.audit_log.entries(), target["repository"], known, datetime.now(timezone.utc))
        reader = next(iter(target["workspaces"]))
        jobs = [("ci", reader, None)] + [
            ("pr", pr["agent"] if pr["agent"] in target["workspaces"] else reader, pr["number"]) for pr in waiting]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda job: (job, *self.read(job[0], job[1], project, job[2])), jobs))
        errors = [error for _, _, error in results if error]

        def change(data):
            checks = data.setdefault("checks", {}).setdefault(project, {})
            for (kind, _, number), found, error in results:
                if error:
                    continue
                entry = {"result": check_result(found.get("ci") or {}), "checked_at": now()}
                if kind == "ci":
                    checks["master"] = entry
                else:
                    checks.setdefault("prs", {})[str(number)] = {
                        **entry, **{key: found.get(key) for key in ("title", "state", "merged", "draft")}}
        self.save(change)
        return {"checked": len(results) - len(errors), "failed": len(errors), "reason": errors[0] if errors else None}

    def dismiss(self, item):
        self.save(lambda data: data.update(dismissed=[*[i for i in data.get("dismissed", []) if i != item], item][-200:]))


    def presence(self, project, agent, action):
        """Run away, free-branch or back. Returns (worked, what the command said)."""
        words = {"away": ["away"], "free-preview": ["free-branch"], "free": ["free-branch", "--execute"],
                 "back": ["back", "--execute"], "backup": ["backup"]}[action]
        ok, output = self.run(words[0], agent, project, *words[1:], timeout=900 if action == "backup" else 120)
        return ok, output if ok else self.last_line(output)

    def give(self, project, agent, to):
        """Hand every open task to someone else. Returns (worked, what happened)."""
        tasks = [t["id"] for t in self.queue(project)["tasks"] if t.get("owner") == agent]
        for task in tasks:
            ok, output = self.run("handoff", agent, project, task, "--to", to, "--note", "Handed over by the owner")
            if not ok:
                return False, f"{task}: {self.last_line(output)}"
        return True, f"Handed over {len(tasks)} task{'' if len(tasks) == 1 else 's'}."

    def backup(self, agent, registry=None):
        """The newest folder named after this agent in the backup folder, or None."""
        root = (registry or self.registry()).get("backup_folder")
        try:
            found = [p for p in Path(root).iterdir() if p.is_dir() and p.name.startswith(f"{agent}-")] if root else []
            return max(found, key=lambda p: p.stat().st_mtime) if found else None
        except OSError:
            return None  # for example, a drive that isn't connected

    def seen(self, project, agent):
        newest = self.chats.newest(project, agent)
        if newest:
            self.save(lambda data: data.setdefault("seen", {}).update({f"{project}--{agent}": newest}))


class Handler(BaseHTTPRequestHandler):
    hub: Hub = None
    port = 8765

    def log_message(self, *args):
        pass

    def allowed(self, write=False):
        """Only this machine and this page, which blocks other websites and DNS rebinding."""
        hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        if self.headers.get("Host") not in hosts:
            return False
        origin = self.headers.get("Origin")
        return not write or ((not origin or origin in {f"http://{host}" for host in hosts})
                             and self.headers.get("X-Workforce") == "1")

    def answer(self, body, kind="application/json", code=200):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        for name, value in (("Content-Type", f"{kind}; charset=utf-8"), ("Content-Length", str(len(body))),
                            ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                            ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                             "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")):
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except ConnectionError:
            pass

    def error(self, text, code=409):
        self.answer({"error": text}, code=code)

    def project(self, wanted):
        names = self.hub.projects()
        return wanted if wanted in names else names[0] if names and not wanted else None

    def agent(self, project, wanted):
        registry = self.hub.registry()
        return wanted if wanted in registry["projects"][project]["workspaces"] and wanted in registry["agents"] else None

    def do_GET(self):
        if not self.allowed():
            return self.error("Forbidden.", 403)
        url = urlparse(self.path)
        if url.path == "/api/health":
            return self.answer({"ok": True, "app": "workforce"})
        if url.path in PAGES:
            name, kind = PAGES[url.path]
            return self.answer((WEB / name).read_bytes(), kind)
        if url.path not in ("/api/companion", "/api/companion/chat", "/api/companion/chat/saved", "/api/companion/chat/models"):
            return self.error("Not found.", 404)
        try:
            query = parse_qs(url.query)
            project = self.project(query.get("project", [None])[0])
            if project and "/chat" in url.path:
                wanted, hub = query.get("agent", [None])[0], self.hub
                agent = ROOM if wanted == ROOM and not url.path.endswith("models") else self.agent(project, wanted)
                if not agent:
                    return self.error("Unknown agent.", 404)
                return self.answer(hub.chats.saved(project, agent) if url.path.endswith("saved") else
                                   hub.usage.models(hub.registry()["agents"][agent]) if url.path.endswith("models") else
                                   hub.chats.view(project, agent))
            return self.answer(self.hub.view(project)) if project else self.error("Add a project to workforce.json first.", 404)
        except (OSError, ValueError, KeyError):
            return self.error("workforce.json can't be read. Check it for mistakes.", 500)

    def do_POST(self):
        if not self.allowed(write=True):
            return self.error("Forbidden.", 403)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length <= 40_000 else None
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.error("Bad request.", 400)
        path, hub = urlparse(self.path).path, self.hub
        if (hub.home / "logs" / "PAUSED").exists() and path not in ALLOWED_WHEN_PAUSED:
            return self.error("Workforce is paused.")
        if path == "/api/shutdown":
            self.answer({"ok": True})
            hub.owner.sign_out()
            hub.chats.close()
            return threading.Thread(target=self.server.shutdown, daemon=True).start()
        if path in ("/api/companion/pause", "/api/companion/resume"):
            problem = hub.set_paused(path.endswith("pause"))
            return self.error(problem) if problem else self.answer({"ok": True})
        project = self.project(body.get("project"))
        if not project:
            return self.error("Unknown project.", 404)
        if path == "/api/companion/check":
            return self.answer(hub.check_github(project))
        if path == "/api/companion/agent/work":
            agent = self.agent(project, body.get("agent"))
            try:
                return self.answer({"text": work.start(hub.registry(), agent, project, str(body.get("text") or "")[:20_000])}) if agent else self.error("Unknown agent.", 404)
            except (work.SessionError, OSError, subprocess.SubprocessError) as problem:
                return self.error(str(problem) if isinstance(problem, work.SessionError) else "The app couldn't be opened.")
        if path == "/api/companion/agent/open-backup":
            folder = hub.backup(self.agent(project, body.get("agent")))
            if not folder or not hasattr(os, "startfile"):  # only Windows has it
                return self.error("That folder can't be opened from here.")
            os.startfile(folder)
            return self.answer({"text": "Opened the folder."})
        if path.startswith("/api/companion/agent/"):
            agent, action = self.agent(project, body.get("agent")), path.rsplit("/", 1)[1]
            to = self.agent(project, body.get("to")) if action == "give" else None
            if not agent or action not in ("away", "free-preview", "free", "back", "give", "backup") or (action == "give" and not to):
                return self.error("Unknown agent.", 404)
            ok, text = hub.give(project, agent, to) if to else hub.presence(project, agent, action)
            return self.answer({"text": text}) if ok else self.error(text)
        if path.startswith("/api/companion/chat/"):
            action = path.rsplit("/", 1)[1]
            if body.get("agent") == ROOM and action == "send":
                agents = body.get("agents") if isinstance(body.get("agents"), list) else []
                problem = hub.chats.ask_room(project, body.get("text"), agents, body.get("rounds"))
                return self.error(problem) if problem else self.answer({"ok": True})
            agent = ROOM if body.get("agent") == ROOM and action != "model" else self.agent(project, body.get("agent"))
            if not agent or action not in ("send", "stop", "fresh", "seen", "model", "open", "archive", "restore", "delete"):
                return self.error("Unknown agent.", 404)
            problem = (hub.chats.change(project, agent, action, body.get("id")) if action in ("open", "archive", "restore", "delete") else
                       hub.chats.pick(project, agent, body.get("model"), body.get("effort"), hub.usage.models(hub.registry()["agents"][agent]))
                       if action == "model" else hub.chats.send(project, agent, body.get("text")) if action == "send" else
                       hub.seen(project, agent) if action == "seen" else getattr(hub.chats, action)(project, agent))
            return self.error(problem) if problem else self.answer({"ok": True})
        if path == "/api/companion/dismiss":
            if not re.fullmatch(r"log:[0-9T:.+-]{10,40}", str(body.get("id"))):
                return self.error("That item can't be dismissed.", 400)
            hub.dismiss(body["id"])
            return self.answer({"ok": True})
        if path == "/api/companion/owner/sign-in":
            hub.owner.sign_in(project)
            return self.answer({"ok": True})
        if path == "/api/companion/owner/sign-out":
            hub.owner.sign_out()
            return self.answer({"ok": True})
        if path in ("/api/companion/owner/post", "/api/companion/owner/decline"):
            digest = str(body.get("digest"))
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                return self.error("Choose a draft.", 400)
            if path.endswith("decline"):
                problem = hub.owner.decline(project, digest)
                return self.error(problem) if problem else self.answer({"ok": True})
            url, problem = hub.owner.post(project, digest)
            return self.error(problem) if problem else self.answer({"url": url})
        return self.error("Not found.", 404)


def make_server(port, hub=None):
    handler = type("BoundHandler", (Handler,), {"hub": hub or Hub()})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    handler.port = server.server_address[1]
    return server


def serve(port, hub=None):
    server = make_server(port, hub)
    print(f"Workforce companion on http://127.0.0.1:{server.server_address[1]}/ (Ctrl+C stops it)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.RequestHandlerClass.hub.owner.sign_out()
        server.RequestHandlerClass.hub.chats.close()
    finally:
        server.server_close()
