# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""What the companion shows: who is doing what, and what is waiting for the owner.

Everything comes from local records (the task queue, the audit log and saved PR
reads). Text from those records is untrusted, so the page only ever shows it as text.
"""

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .presence import NOT_WORK

ACTIVE_MINUTES = 10
PR_DAYS = 14
LOG_DAYS = 3
PLAIN = {"git.push": "push", "pull_request.create_draft": "draft PR", "issue.comment": "issue comment",
         "issue.create": "new issue", "pr.comment": "PR comment", "discussion-comment": "discussion comment",
         "discussion-reply": "discussion reply", "pr-ready": "ready-for-review change", "owner.post": "post under your name"}


class AuditLog:
    """Reads the audit log again only when it has changed. Damaged lines are skipped."""

    def __init__(self, path: Path):
        self.path, self._stamp, self._entries = path, None, []
        self._lock = threading.Lock()

    def entries(self):
        try:
            stat = self.path.stat()
        except OSError:
            return []
        with self._lock:
            if self._stamp != (stat.st_mtime_ns, stat.st_size):
                entries = []
                with self.path.open(encoding="utf-8", errors="replace") as file:
                    for line in file:
                        try:
                            entry = json.loads(line)
                            entry["at"] = datetime.fromisoformat(entry["timestamp"])
                            entry["at"].utcoffset().total_seconds()  # must carry a time zone
                        except (ValueError, KeyError, TypeError, AttributeError):
                            continue
                        entries.append(entry)
                self._stamp, self._entries = (stat.st_mtime_ns, stat.st_size), entries
            return self._entries


def ready_prs(entries, repository, saved, now):
    """PRs an agent marked ready, newest first, minus those GitHub says are finished."""
    latest = {}
    for entry in entries:
        if (entry.get("repository") == repository and entry.get("status") == "success"
                and entry.get("operation") in ("pr-ready", "pr-draft", "pr-close")
                and isinstance(entry.get("number"), int)):
            latest[entry["number"]] = entry
    found = []
    for number, entry in latest.items():
        if entry["operation"] != "pr-ready" or now - entry["at"] > timedelta(days=PR_DAYS):
            continue
        live = saved.get(str(number)) or {}
        if live.get("merged") or live.get("state") == "closed" or live.get("draft"):
            continue
        found.append({"number": number, "agent": entry.get("agent"), "at": entry["timestamp"],
                      "title": live.get("title"), "result": live.get("result"),
                      "checked_at": live.get("checked_at")})
    return sorted(found, key=lambda pr: pr["at"], reverse=True)


def draft_item(draft, repository, names):
    kind, number = draft["kind"], draft.get("number")
    page = {"issue-comment": "issues", "pr-comment": "pull"}.get(kind, "discussions")
    place = {"issue-comment": "issue", "pr-comment": "PR"}.get(kind, "discussion")
    return {"kind": "draft", "id": f"draft:{draft['digest']}", "agent": draft["agent"], "digest": draft["digest"],
            "code": draft["digest"][:6].upper(), "body": draft["body"], "heading": draft.get("title"),
            "title": f"{names.get(draft['agent'], 'An agent')} wants to post as you",
            "detail": "A new issue" if kind == "issue" else
                      f"{'Reply' if kind == 'discussion-reply' else 'Comment'} on {place} #{number}",
            "url": f"https://github.com/{repository}/{page}/{number}" if number else None,
            "at": datetime.fromtimestamp(draft["created"], timezone.utc).isoformat(), "can_dismiss": False}


def needs_you(entries, tasks, repository, saved, names, dismissed, now, drafts=()):
    items = [draft_item(draft, repository, names) for draft in drafts if draft.get("repository") == repository]
    for task in tasks:
        if task.get("state") == "blocked":
            items.append({"kind": "blocked", "id": f"task:{task['id']}", "agent": task.get("owner"),
                          "title": f"{names.get(task.get('owner'), 'An agent')} is stuck on {plain_title(task['id'])}",
                          "detail": task.get("note") or "No note was left.", "can_dismiss": False})
    for pr in ready_prs(entries, repository, saved, now):
        items.append({"kind": "pr", "id": f"pr:{pr['number']}", "agent": pr["agent"], "number": pr["number"],
                      "title": f"#{pr['number']} {pr['title']}" if pr["title"] else f"PR #{pr['number']}",
                      "detail": f"{names.get(pr['agent'], 'An agent')} marked it ready for you to review",
                      "result": pr["result"], "checked_at": pr["checked_at"],
                      "url": f"https://github.com/{repository}/pull/{pr['number']}", "can_dismiss": False})
    done = {(e.get("agent"), e.get("operation"), e.get("number"), e.get("branch")): e["at"]
            for e in entries if e.get("status") in ("success", "already_set", "verified_existing")}
    for entry in reversed(entries):
        if now - entry["at"] > timedelta(days=LOG_DAYS):
            break
        status, operation = entry.get("status"), entry.get("operation")
        key = f"log:{entry['timestamp']}"
        if entry.get("repository") != repository or key in dismissed:
            continue
        name = names.get(entry.get("agent"), "An agent")
        where = f" on #{entry['number']}" if entry.get("number") else ""
        if status == "owner_review_requested":
            title, detail = f"{name} flagged something{where}", entry.get("reason") or "No reason was left."
        elif status == "unconfirmed":
            later = done.get((entry.get("agent"), operation, entry.get("number"), entry.get("branch")))
            if later and later > entry["at"]:
                continue
            title = f"{name}'s {PLAIN.get(operation, operation)}{where} wasn't confirmed"
            detail = "GitHub never confirmed it. Check whether it went through before anyone retries."
        elif status == "revocation_failed" and now - entry["at"] < timedelta(hours=1):
            title = f"A GitHub token {name} used may still be active"
            detail = "It expires by itself within an hour."
        else:
            continue
        items.append({"kind": "log", "id": key, "agent": entry.get("agent"), "title": title,
                      "detail": detail, "at": entry["timestamp"], "can_dismiss": True})
    return items


def plain_title(task_id):
    """'eng-450-ui-kit' reads as 'Ui kit'. The page keeps the real ID on hover."""
    words = [word for word in re.split(r"[-_.]+", task_id) if not word.isdigit()]
    if len(words) > 1 and words[0] == "eng":
        words = words[1:]
    text = " ".join(word.upper() if word in ("api", "ci", "pr", "ui") else word for word in words)
    return text[:1].upper() + text[1:] or task_id


def updated(task):
    history = task.get("history") or []
    return history[-1].get("time") if history else None


def summary(state, entries, dismissed=(), now=None, drafts=()):
    """Shape the server's state into the companion's two views."""
    now = now or datetime.now(timezone.utc)
    queue, repository = state["coordination"], state["repository"]
    last = {e.get("agent"): e for e in entries if e.get("repository") == repository and e.get("operation") not in NOT_WORK}
    agents = []
    for desk in state["desks"]:
        seen = last.get(desk["id"])
        tasks = [t for t in queue["tasks"] if t.get("owner") == desk["id"] and t.get("state") != "blocked"]
        tasks.sort(key=lambda t: updated(t) or "", reverse=True)
        reviews = [plain_title(t["id"]) for t in queue["tasks"] if t.get("reviewer") == desk["id"]]
        away = desk.get("away")
        if away and not away.get("branch") and seen and seen["at"] > datetime.fromisoformat(away["since"]):
            away = None  # it has done something since, so it's back
        agents.append({
            "away": {"note": away.get("note"), "branch": away.get("branch")} if away else None,
            "id": desk["id"], "name": desk["name"], "color": desk["color"],
            "active": bool(not away and seen and now - seen["at"] < timedelta(minutes=ACTIVE_MINUTES)),
            "last_at": seen["timestamp"] if seen else None,
            "tasks": [{"id": t["id"], "title": plain_title(t["id"]), "state": t["state"], "note": t.get("note"),
                       "updated": updated(t)} for t in tasks],
            "reviews": reviews, "branch": None if desk["detached"] else desk["branch"],
            "changed_files": desk["dirty_count"], "unpushed": desk["unpushed"],
        })
    names = {desk["id"]: desk["name"].split()[0] for desk in state["desks"]}
    saved = state["ci"].get("prs", {})
    branch = state["ci"].get("master", {})
    return {
        "project": state["project"], "projects": state["projects"], "repository": repository,
        "paused": queue["paused"], "queue_error": queue.get("error"), "agents": agents,
        "needs_you": needs_you(entries, queue["tasks"], repository, saved, names, set(dismissed), now, drafts),
        "default_branch": {"name": state["default_branch"], "result": branch.get("result"),
                           "checked_at": branch.get("checked_at"), "error": branch.get("error")},
    }
