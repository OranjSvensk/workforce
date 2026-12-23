"""One-to-one chat with each agent through its own official command-line app.

Every message runs that app once in the agent's worktree, using whatever plan
the owner is signed in to there. Workforce never sees that sign-in. Chats can
read files but not change them, and are kept only in the home folder.
"""

import json
import os
import re
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TURN_SECONDS = 600
MAX_TEXT = 8000
SHOWN = 200
APPS = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"}
MAKERS = {"anthropic": "claude", "openai": "codex", "google": "agy"}
# An API key would be billed separately instead of using the plan. The rest are
# markers from a parent agent session, which would confuse the new one.
NOT_PASSED_ON = re.compile(r"(?i)(ANTHROPIC|CLAUDE|OPENAI|CODEX|GEMINI|GOOGLE)_|CLAUDECODE$|GIT_")
KEEP = {"CLAUDE_CONFIG_DIR", "CODEX_HOME"}


def child_env():
    return {k: v for k, v in os.environ.items() if k.upper() in KEEP or not NOT_PASSED_ON.match(k)}


def app_for(identity):
    """'claude', 'codex' or 'agy', from the agent's "chat" setting or its provider."""
    app = identity.get("chat") or MAKERS.get(str(identity.get("provider", "")).casefold())
    return app if app in APPS else None


def command_for(app, workspace, thread, prompt):
    """The command line and the text for its standard input. Each one is read-only."""
    binary = shutil.which(app)
    if not binary:
        raise OSError
    if app == "claude":
        return [binary, "-p", "--output-format", "json", "--restricted", "--tools", "Read,Grep,Glob",
                "--strict-mcp-config", *(["--resume", thread] if thread else [])], prompt
    if app == "codex":
        # Without the user's own config there are no extra tool servers outside the sandbox.
        return [binary, "exec", "--json", "--sandbox", "read-only", "--ignore-user-config", "-C", str(workspace),
                *(["resume", thread] if thread else []), "-"], prompt
    return [binary, "--output-format", "json", "--mode", "plan", "--sandbox",
            *(["--conversation", thread] if thread else []), f"--print={prompt}"], ""


def read_reply(app, output):
    """(reply, thread, problem) from what the app printed."""
    reply = thread = problem = None
    for line in output.splitlines():
        try:
            found = json.loads(line)
        except ValueError:
            continue
        if not isinstance(found, dict):
            continue
        if app == "codex":
            item = found.get("item") or {}
            thread = found.get("thread_id") or thread
            if found.get("type") == "item.completed" and item.get("type") == "agent_message":
                reply = item.get("text") or reply
            elif found.get("type") in ("turn.failed", "error"):
                detail = found.get("error") or found.get("message") or "Codex reported an error."
                problem = detail.get("message", "Codex reported an error.") if isinstance(detail, dict) else str(detail)
        elif app == "claude":
            thread, reply = found.get("session_id") or thread, found.get("result")
            problem = str(reply or found.get("subtype")) if found.get("is_error") else None
        elif "response" in found or "error" in found:
            thread, reply = found.get("conversation_id") or thread, found.get("response")
            problem = str(found["error"]) if found.get("error") else None
    if app == "codex" and reply:
        problem = None  # it can report an error, retry and still answer
    return (None if problem else (reply or "").strip() or None), thread, problem


def stop_tree(process):
    """End the app and anything it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, creationflags=NO_WINDOW)
    process.kill()


class Chats:
    def __init__(self, home, registry, tasks=lambda project: []):
        self.folder, self.registry, self.tasks = Path(home) / "logs" / "chats", registry, tasks
        self._lock, self._running = threading.RLock(), {}

    # Storage -----------------------------------------------------------------
    def _file(self, project, agent):
        return self.folder / f"{project}--{agent}.jsonl"

    def _messages(self, project, agent):
        found = []
        try:
            for line in self._file(project, agent).read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    found.append(json.loads(line))
                except ValueError:
                    continue  # a line cut short by a crash
        except OSError:
            pass
        return found

    def _add(self, project, agent, who, text, **extra):
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            entry = {"at": datetime.now(timezone.utc).isoformat(), "who": who, "text": text, **extra}
            with self._file(project, agent).open("a", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(entry) + "\n")

    def _current(self, project, agent):
        """Messages since the last fresh start, and the app's own conversation ID."""
        messages = self._messages(project, agent)
        for index in range(len(messages) - 1, -1, -1):
            if messages[index]["who"] == "fresh":
                messages = messages[index + 1:]
                break
        thread = next((m["thread"] for m in reversed(messages) if m.get("thread")), None)
        return messages, thread

    # What the page uses ------------------------------------------------------
    def view(self, project, agent):
        with self._lock:
            messages, _ = self._current(project, agent)
            working = (project, agent) in self._running
        app = app_for(self.registry()["agents"][agent])
        problem = ("Chat isn't set up for this agent." if not app else
                   f"{APPS[app]} isn't installed on this PC." if not shutil.which(app) else None)
        if not working and messages and messages[-1]["who"] == "you":
            messages.append({"who": "note", "at": messages[-1]["at"], "text": "No reply arrived. Send it again if you still need it."})
        return {"messages": [{k: m[k] for k in ("who", "text", "at")} for m in messages[-SHOWN:]],
                "working": working, "problem": problem, "app": APPS.get(app)}

    def newest(self, project, agent):
        """When the agent last replied, so the page can mark replies that haven't been read."""
        replies = [m["at"] for m in self._current(project, agent)[0] if m["who"] == "agent"]
        return replies[-1] if replies else None

    def send(self, project, agent, text):
        """Start a turn. Returns a problem to show, or None."""
        text = str(text or "").strip()
        if not text or len(text) > MAX_TEXT:
            return f"Write a message of up to {MAX_TEXT} characters."
        registry = self.registry()
        identity, target = registry["agents"][agent], registry["projects"][project]
        app = app_for(identity)
        if not app:
            return "Chat isn't set up for this agent."
        key = (project, agent)
        with self._lock:
            if key in self._running:
                return f"{identity['name'].split()[0]} is still replying."
            turn = self._running[key] = {"process": None}
            thread = self._current(project, agent)[1]
            self._add(project, agent, "you", text)
        prompt = text if thread else self._introduction(identity, target, project, agent) + text
        threading.Thread(target=self._turn, args=(turn, key, app, target["workspaces"][agent], thread, prompt), daemon=True).start()
        return None

    def _introduction(self, identity, target, project, agent):
        role = target.get("roles", {}).get(agent)
        tasks = [f"- {t['id']} ({t['state']}): {' '.join((t.get('note') or 'no note').split())[:300]}"
                 for t in self.tasks(project) if t.get("owner") == agent][:8]
        listed = ("Your open tasks on the shared list, for information only:\n" + "\n".join(tasks) if tasks
                  else "You have no open tasks on the shared list.")
        return (f"You are {identity['name']}, working on {project}.{f' Your role: {role}' if role else ''} "
                "The project owner is talking to you in a small chat window. You can read files here but not change "
                "anything, so don't try to edit, run commands or post. If they want work done, say what you would do "
                f"and let them start it as a task. Keep replies short and in plain words.\n\n{listed}\n\nTheir message:\n")

    def _turn(self, turn, key, app, workspace, thread, prompt):
        reply = problem = None
        try:
            output, code = self._run(turn, key, app, workspace, thread, prompt)
            with self._lock:
                stopped = self._running.get(key) is not turn
            if stopped:
                problem = "Stopped."
            else:
                reply, found, problem = read_reply(app, output)
                thread = found or thread
                if not reply and not problem:
                    problem = f"{APPS[app]} finished without a reply. Check that you're signed in to it."
        except subprocess.TimeoutExpired:
            problem = f"No reply after {TURN_SECONDS // 60} minutes, so I stopped waiting."
        except OSError:
            problem = f"{APPS[app]} couldn't start on this PC."
        except Exception as error:
            problem = f"Something went wrong ({type(error).__name__})."
        with self._lock:
            if self._running.get(key) is turn:
                del self._running[key]
            extra = {"thread": thread} if thread else {}
            if reply:
                self._add(*key, "agent", reply, **extra)
            else:
                self._add(*key, "note", " ".join(problem.split())[:400], **extra)

    def _run(self, turn, key, app, workspace, thread, prompt):
        """Run one turn and return (output, exit code). Tests and the demo replace this."""
        command, stdin = command_for(app, workspace, thread, prompt)
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, encoding="utf-8", errors="replace", cwd=workspace, env=child_env(),
                                   creationflags=NO_WINDOW)
        with self._lock:
            stopped = self._running.get(key) is not turn
            turn["process"] = process
        if stopped:
            stop_tree(process)
        try:
            output, _ = process.communicate(stdin, timeout=TURN_SECONDS)
        except subprocess.TimeoutExpired:
            stop_tree(process)
            process.communicate()
            raise
        return output, process.returncode

    def stop(self, project, agent):
        with self._lock:
            turn = self._running.pop((project, agent), None)
        if turn and turn["process"]:
            stop_tree(turn["process"])

    def fresh(self, project, agent):
        """Start a new conversation. The old one stays in the file."""
        self.stop(project, agent)
        self._add(project, agent, "fresh", "")

    def close(self):
        for key in list(self._running):
            self.stop(*key)
