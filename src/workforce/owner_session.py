"""The owner's GitHub sign-in for posting under their own account.

The token lives in this process's memory and nowhere else: it is passed to the
Workforce CLI on standard input, never returned by the API, and forgotten on
sign-out, on expiry and when the server stops.
"""

import json
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DRAFT_DAYS = 7


def waiting_drafts(home: Path, project):
    """Drafts the owner hasn't decided on, oldest first. Read-only."""
    path = home / "logs" / "workforce-state.sqlite3"
    if not path.is_file():
        return []
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_drafts'").fetchone():
                return []
            rows = db.execute("SELECT created, data FROM owner_drafts WHERE project=? AND state='waiting' "
                              "AND created>? ORDER BY created", (project, time.time() - DRAFT_DAYS * 86400))
            return [{**json.loads(data), "created": created} for created, data in rows]
        finally:
            db.close()
    except (sqlite3.Error, ValueError):
        return []


class OwnerSession:
    def __init__(self, command):
        self._command = command  # turns CLI arguments into a full command line
        self._lock, self._busy = threading.Lock(), threading.Lock()
        self._attempt, self._process = 0, None
        self._clear()

    def _clear(self, error=None):
        self._token, self._expires, self._login = None, 0, None
        self._project, self._code, self._error, self._waiting = None, None, error, False

    def status(self, project):
        """What the page may know. The token is never part of it."""
        with self._lock:
            if self._token and time.time() >= self._expires:
                self._clear("Your GitHub sign-in ended. Sign in again to post.")
            state = "signed_in" if self._token and self._project == project else "waiting" if self._waiting else "signed_out"
            return {"state": state, "code": self._code, "login": self._login if state == "signed_in" else None,
                    "error": self._error}

    def sign_in(self, project):
        with self._lock:
            if self._waiting:
                return None
            old = self._token
            self._clear()
            self._waiting = True
            self._attempt += 1
            attempt = self._attempt
        if old:
            self._run(old, "owner-sign-out", project)
        threading.Thread(target=self._sign_in, args=(project, attempt), daemon=True).start()
        return None

    def _sign_in(self, project, attempt):
        last, signed_in = "", False
        try:
            process = subprocess.Popen(self._command("owner-sign-in", project), stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True,
                                       encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
            with self._lock:
                if attempt == self._attempt:
                    self._process = process
                else:  # cancelled while it was starting
                    process.kill()
            with process.stdout:
                for line in process.stdout:
                    try:
                        found = json.loads(line)
                    except ValueError:
                        last = line.strip().replace("[workforce] ", "") or last
                        continue
                    with self._lock:
                        cancelled = attempt != self._attempt
                        if cancelled:
                            pass
                        elif "user_code" in found:
                            self._code = found["user_code"]
                        elif "token" in found:
                            self._token, self._login, self._project = found["token"], found["login"], project
                            self._expires = time.time() + found["expires_in"] - 60
                            self._code, self._waiting, signed_in = None, False, True
                    if cancelled and "token" in found:  # approved after the owner pressed Cancel
                        self._run(found["token"], "owner-sign-out", project, timeout=40)
            process.wait(10)
        except (OSError, KeyError, TypeError, subprocess.SubprocessError):
            last = "The GitHub sign-in could not start."
        finally:
            with self._lock:
                if attempt == self._attempt:
                    self._process = None
                if attempt == self._attempt and not signed_in:
                    self._clear(last or "The GitHub sign-in stopped.")

    def _run(self, token, *args, timeout=150):
        """Run one owner command with the token on standard input."""
        try:
            done = subprocess.run(self._command(*args), input=(token or "") + "\n", capture_output=True, text=True,
                                  timeout=timeout, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return False, "Workforce could not run."
        lines = [line for line in done.stdout.splitlines() if line.strip()]
        return done.returncode == 0, lines[-1].replace("[workforce] ", "") if lines else ""

    def post(self, project, digest):
        """Returns (url, error). The CLI asks for Windows Hello before anything is sent."""
        if not self._busy.acquire(blocking=False):
            return None, "Already waiting for an answer."
        try:
            if self.status(project)["state"] != "signed_in":
                return None, "Sign in to GitHub first."
            ok, output = self._run(self._token, "owner-post", project, digest)
            if not ok:
                return None, output or "Nothing was posted."
            try:
                return json.loads(output)["url"], None
            except (ValueError, KeyError, TypeError):
                return None, "Workforce gave no link. Check GitHub before trying again."
        finally:
            self._busy.release()

    def decline(self, project, digest):
        ok, output = self._run(None, "owner-decline", project, digest, timeout=30)
        return None if ok else output

    def sign_out(self, project=None):
        with self._lock:
            token, name, process = self._token, self._project or project, self._process
            self._attempt += 1
            self._clear()
        if process:
            process.kill()
        if token and name:
            ok, output = self._run(token, "owner-sign-out", name, timeout=40)
            return None if ok else output
        return None
