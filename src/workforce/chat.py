"""One-to-one chat with each agent through its own official command-line app.

Every message runs that app once in the agent's worktree, using whatever plan
the owner is signed in to there. Workforce never sees that sign-in. Chats can
read files but not change them, and are kept only in the home folder.
"""

import json
import os
import re
import secrets
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TURN_SECONDS = 600
MAX_TEXT = 8000
SHOWN = 200
CONVERSATION = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")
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


def command_for(app, workspace, thread, prompt, model=None):
    """The command line and the text for its standard input. Each one is read-only."""
    binary = shutil.which(app)
    if not binary:
        raise OSError
    chosen = ["--model", model] if model else []
    if app == "claude":
        return [binary, "-p", *chosen, "--output-format", "json", "--restricted", "--tools", "Read,Grep,Glob",
                "--strict-mcp-config", *(["--resume", thread] if thread else [])], prompt
    if app == "codex":
        # Without the user's own config there are no extra tool servers outside the sandbox.
        return [binary, "exec", "--json", "--sandbox", "read-only", "--ignore-user-config", *chosen, "-C", str(workspace),
                *(["resume", thread] if thread else []), "-"], prompt
    return [binary, *chosen, "--output-format", "json", "--mode", "plan", "--sandbox",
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

    # Storage: one file per conversation, and one small file of choices per agent ----
    def _folder(self, project, agent):
        folder = self.folder / f"{project}--{agent}"
        old = self.folder / f"{project}--{agent}.jsonl"
        if old.is_file():  # written before conversations had their own files
            with self._lock:
                if old.is_file():
                    self._split(old, folder)
        return folder

    @staticmethod
    def _split(old, folder):
        folder.mkdir(parents=True, exist_ok=True)
        parts = [[]]
        for line in old.read_text(encoding="utf-8", errors="replace").splitlines():
            if '"who": "fresh"' in line:
                parts.append([])
            else:
                parts[-1].append(line)
        name = None
        for number, lines in enumerate(parts):
            if lines:
                name = f"20260101-000000-{number:04x}"
                (folder / f"{name}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        if parts[-1]:
            (folder / "choices.json").write_text(json.dumps({"current": name}), encoding="utf-8")
        old.rename(old.with_suffix(".jsonl.moved"))

    def _choices(self, project, agent):
        try:
            found = json.loads((self._folder(project, agent) / "choices.json").read_text(encoding="utf-8"))
            return found if isinstance(found, dict) else {}
        except (OSError, ValueError):
            return {}

    def _choose(self, project, agent, **changes):
        with self._lock:
            folder = self._folder(project, agent)
            folder.mkdir(parents=True, exist_ok=True)
            staged = folder / "choices.tmp"
            staged.write_text(json.dumps({**self._choices(project, agent), **changes}), encoding="utf-8")
            staged.replace(folder / "choices.json")

    def _file(self, project, agent, conversation):
        if not CONVERSATION.fullmatch(str(conversation)):
            raise ValueError("Unknown conversation.")
        return self._folder(project, agent) / f"{conversation}.jsonl"

    def _messages(self, project, agent, conversation):
        found = []
        if conversation:
            try:
                for line in self._file(project, agent, conversation).read_text(encoding="utf-8", errors="replace").splitlines():
                    try:
                        found.append(json.loads(line))
                    except ValueError:
                        continue  # a line cut short by a crash
            except OSError:
                pass
        return found

    def _add(self, project, agent, conversation, who, text, **extra):
        with self._lock:
            path = self._file(project, agent, conversation)
            path.parent.mkdir(parents=True, exist_ok=True)
            entry = {"at": datetime.now(timezone.utc).isoformat(), "who": who, "text": text, **extra}
            with path.open("a", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(entry) + "\n")

    def _current(self, project, agent):
        """The open conversation: its ID, its messages and the app's own ID for it."""
        conversation = self._choices(project, agent).get("current")
        messages = self._messages(project, agent, conversation)
        thread = next((m["thread"] for m in reversed(messages) if m.get("thread")), None)
        return conversation, messages, thread

    # What the page uses ------------------------------------------------------
    def view(self, project, agent):
        with self._lock:
            conversation, messages, _ = self._current(project, agent)
            working = (project, agent) in self._running
        app = app_for(self.registry()["agents"][agent])
        problem = ("Chat isn't set up for this agent." if not app else
                   f"{APPS[app]} isn't installed on this PC." if not shutil.which(app) else None)
        if not working and messages and messages[-1]["who"] == "you":
            messages.append({"who": "note", "at": messages[-1]["at"], "text": "No reply arrived. Send it again if you still need it."})
        return {"messages": [{k: m[k] for k in ("who", "text", "at")} for m in messages[-SHOWN:]],
                "working": working, "problem": problem, "app": APPS.get(app), "conversation": conversation,
                "model": self.model(project, agent)}

    def newest(self, project, agent):
        """When the agent last replied, so the page can mark replies that haven't been read."""
        replies = [m["at"] for m in self._current(project, agent)[1] if m["who"] == "agent"]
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
            conversation, _, thread = self._current(project, agent)
            if not conversation:
                conversation = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
                self._choose(project, agent, current=conversation)
            turn["conversation"], turn["model"] = conversation, self.model(project, agent)
            self._add(project, agent, conversation, "you", text)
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
                self._add(*key, turn["conversation"], "agent", reply, **extra)
            else:
                self._add(*key, turn["conversation"], "note", " ".join(problem.split())[:400], **extra)

    def _run(self, turn, key, app, workspace, thread, prompt):
        """Run one turn and return (output, exit code). Tests and the demo replace this."""
        command, stdin = command_for(app, workspace, thread, prompt, turn["model"])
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

    # Conversations and models --------------------------------------------------
    def model(self, project, agent):
        return self._choices(project, agent).get("model")

    def pick(self, project, agent, model, offered):
        """Use this model from the next message on. None means the app's own default."""
        if model is not None and model not in {each["id"] for each in offered}:
            return "That model isn't offered by this agent's app."
        self._choose(project, agent, model=model)

    def saved(self, project, agent):
        """Every conversation, newest first."""
        choices, found = self._choices(project, agent), []
        for path in self._folder(project, agent).glob("*.jsonl"):
            messages = self._messages(project, agent, path.stem)
            title = next((m["text"] for m in messages if m["who"] == "you"), "Empty chat")
            found.append({"id": path.stem, "title": " ".join(title.split())[:80], "at": messages[-1]["at"] if messages else "",
                          "count": sum(m["who"] != "note" for m in messages), "open": path.stem == choices.get("current"),
                          "archived": path.stem in choices.get("archived", [])})
        return sorted(found, key=lambda each: each["at"], reverse=True)

    def fresh(self, project, agent):
        """Start a new conversation. The old one stays in the list."""
        self.stop(project, agent)
        self._choose(project, agent, current=None)

    def change(self, project, agent, action, conversation):
        """Open, archive, restore or delete one conversation. Returns a problem, or None."""
        with self._lock:
            if (project, agent) in self._running:
                return "Wait for the reply, or stop it first."
            try:
                path = self._file(project, agent, conversation)
            except ValueError:
                return "Unknown conversation."
            if not path.is_file():
                return "That conversation is gone."
            choices = self._choices(project, agent)
            archived = [each for each in choices.get("archived", []) if each != conversation]
            current = choices.get("current")
            if action == "open":
                current = conversation
            elif action in ("archive", "delete"):
                current = None if current == conversation else current
                if action == "archive":
                    archived.append(conversation)
                else:
                    path.unlink()
            self._choose(project, agent, current=current, archived=archived)

    def close(self):
        for key in list(self._running):
            self.stop(*key)
