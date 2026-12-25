# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""The append-only log of every operation, including why one failed."""

import json
import os
import re
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from .auth import ROOT

LOG_DIR = ROOT / "logs"
AUDIT_FILE = LOG_DIR / "audit.jsonl"
# Errors these modules raise with text that is already safe to show the operator.
SAFE_ERRORS = {"DraftPullError", "FetchError", "IssueError", "OnboardingError",
               "PullRequestReadError", "PushError", "SessionError"}
API_ERROR = re.compile(r"GitHub API error \d{3}: [A-Z]+ /[A-Za-z0-9/_.\-\[\]]*")


def failure_reason(error):
    """A short reason for the log. Unknown errors give only their type name."""
    text = " ".join(str(error).split())
    if type(error).__name__ not in SAFE_ERRORS and not API_ERROR.fullmatch(text):
        return type(error).__name__
    text = re.sub(r"(?:gh[pousr]_|github_pat_)\w+", "[redacted]", text)
    return text[:300] or type(error).__name__


def with_reason(details):
    """Add why an operation is failing. Call inside the finally block that logs it."""
    error = sys.exc_info()[1]
    return details if error is None else {**details, "reason": failure_reason(error)}


def audit_lines(path):
    """Yield (entry, line) for each log line. A damaged line yields (None, line)."""
    if not path.exists():
        return
    with path.open(encoding="utf-8", errors="replace") as file:
        for line in file:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                entry = None
            yield (entry if isinstance(entry, dict) else None), line


@contextmanager
def _log_lock(path, seconds=5):
    """Let one process append at a time. After the wait, write anyway: a record beats none."""
    with path.open("a+b") as handle:
        deadline = time.monotonic() + seconds
        held = False
        while not held:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
            except OSError:
                if time.monotonic() > deadline:
                    break
                time.sleep(.02)
        try:
            yield
        finally:
            if held:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)


def audit(agent, operation, repository, status, **details):
    """Record an operation without storing credentials."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "agent": agent,
        "operation": operation,
        "repository": repository,
        "status": status,
        **details,
    }

    record = (json.dumps(entry) + "\n").encode("utf-8")
    with _log_lock(AUDIT_FILE.with_suffix(".lock")), AUDIT_FILE.open("a+b") as file:
        # Close off a line that a crash left half written, so this one stays readable.
        if file.seek(0, os.SEEK_END):
            file.seek(-1, os.SEEK_END)
            if file.read(1) != b"\n":
                record = b"\n" + record
        file.write(record)
