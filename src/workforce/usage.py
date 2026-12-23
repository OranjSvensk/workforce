"""How much of each plan is used, as reported by the agents' own apps.

None of these send a message to a model, so checking uses nothing.
"""

import json
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone

from .chat import NO_WINDOW, app_for, child_env, stop_tree

EVERY_SECONDS = 600
WAIT_SECONDS = 45


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat() if isinstance(seconds, (int, float)) else None


def row(label, used, resets):
    return {"label": label, "used": max(0, min(100, round(float(used)))), "resets": resets}


def codex_rows(result):
    limits = result.get("rateLimits") or {}
    rows = []
    for part in (limits.get("primary"), limits.get("secondary")):
        if part:
            minutes = part.get("windowDurationMins") or 0
            label = "Week" if minutes >= 10000 else f"{round(minutes / 60)} hours"
            rows.append(row(label, part["usedPercent"], stamp(part.get("resetsAt"))))
    return rows


def claude_rows(output):
    for line in output.splitlines():
        try:
            report = json.loads(line).get("usage_report")
        except (ValueError, AttributeError):
            continue
        if report:
            names = {"session": "5 hours", "weekly_all": "Week"}
            return [row(names[limit["kind"]], limit["percent"], limit.get("resets_at"))
                    for limit in (report.get("rate_limits") or {}).get("limits", []) if limit.get("kind") in names]
    return []


def agy_rows(output):
    rows = []
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[0].startswith("Gemini") and parts[2].endswith("%"):
            rows.append(row("Week" if "Weekly" in parts[1] else "5 hours", 100 - float(parts[2][:-1]),
                            (parts[3].strip() or None) if len(parts) > 3 else None))
    return rows


def ask(command, text=""):
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                               encoding="utf-8", errors="replace", env=child_env(), cwd=tempfile.gettempdir(), creationflags=NO_WINDOW)
    timer = threading.Timer(WAIT_SECONDS, stop_tree, (process,))
    timer.start()
    return process, timer


def read(app):
    """Rows for one app, or [] when it can't say."""
    binary = shutil.which(app)
    if not binary:
        return []
    if app == "codex":
        process, timer = ask([binary, "app-server"])
        try:
            for message in ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "workforce", "title": "Workforce", "version": "1"}}},
                            {"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read", "params": None}):
                process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            for line in process.stdout:
                found = json.loads(line) if line.startswith("{") else {}
                if found.get("id") == 2:
                    return codex_rows(found.get("result") or {})
            return []
        finally:
            timer.cancel()
            stop_tree(process)
            process.stdin.close()
            process.stdout.close()
            process.wait(10)
    command = ([binary, "-p", "/usage", "--output-format", "stream-json", "--verbose", "--restricted", "--tools", "",
                "--strict-mcp-config", "--no-session-persistence"] if app == "claude" else [binary, "usage"])
    process, timer = ask(command)
    try:
        output, _ = process.communicate("")
    finally:
        timer.cancel()
    return claude_rows(output) if app == "claude" else agy_rows(output)


class Usage:
    """Keeps the latest answer from each app and refreshes it in the background."""

    def __init__(self, reader=read):
        self.reader, self._lock, self._found, self._asked = reader, threading.Lock(), {}, {}

    def of(self, identity):
        app = app_for(identity)
        if not app:
            return None
        with self._lock:
            if time.monotonic() - self._asked.get(app, -EVERY_SECONDS) >= EVERY_SECONDS:
                self._asked[app] = time.monotonic()
                threading.Thread(target=self._refresh, args=(app,), daemon=True).start()
            rows = self._found.get(app)
        if not rows:
            return None
        now = datetime.now(timezone.utc)
        rows = [r if not r["resets"] or datetime.fromisoformat(r["resets"]) > now else {**r, "used": 0, "resets": None} for r in rows]
        full = [r for r in rows if r["used"] >= 100]
        return {"rows": rows, "out": bool(full), "until": max((r["resets"] for r in full if r["resets"]), default=None)}

    def _refresh(self, app):
        try:
            rows = self.reader(app)
        except Exception:  # an app that changed its output only costs this line in the companion
            rows = []
        with self._lock:
            if rows:
                self._found[app] = rows
