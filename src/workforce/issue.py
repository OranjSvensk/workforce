# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Open an issue, or create missing labels, as an agent's GitHub App."""

import json
import re
from pathlib import Path
from urllib.parse import quote

from .auth import api_request
from .audit import audit, with_reason
from .status import create_token
from .session import assignment, verified_app_config


class IssueError(Exception):
    """An operator-facing issue or label error."""


LABEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 :_.\-]{0,49}")
LABEL_COLOR = re.compile(r"[0-9a-fA-F]{6}")
MAX_LABELS = 10
MAX_TITLE = 256
MAX_BODY = 60000


def _target(agent, project):
    identity, target = assignment(agent, project)
    config, key_path = verified_app_config(agent, identity, target)
    repository = target["repository"]
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository) or repository.split("/")[-1] in {".", ".."}:
        raise IssueError("Invalid registered GitHub repository.")
    return identity, config, key_path, repository


def _checked_labels(labels):
    seen = []
    for label in labels or []:
        if not LABEL_NAME.fullmatch(label):
            raise IssueError(f"Label names use letters, digits, spaces and : _ . - (up to 50 characters): {label!r}")
        if label.casefold() not in (s.casefold() for s in seen):
            seen.append(label)
    if len(seen) > MAX_LABELS:
        raise IssueError(f"Use at most {MAX_LABELS} labels.")
    return seen


def _with_token(agent, operation, repository, config, key_path, details, work, *, scope="issues", access="write", extra=None):
    """Run one scoped operation, always revoke and audit."""
    audit(agent, operation, repository, "started", **details)
    token = None
    state = {"status": "failed"}
    try:
        token = create_token(config, key_path, repository.split("/")[1], {
            "metadata": "read", scope: access, **(extra or {}),
        }, verify_identity=True)
        info = api_request("GET", f"/repos/{repository}", token)
        if info["full_name"].casefold() != repository.casefold():
            raise IssueError("GitHub reported a different repository.")
        work(token, f"/repos/{repository}", state)
    except RuntimeError as error:
        raise IssueError(str(error)) from error
    finally:
        details = with_reason(details)
        try:
            if token is not None:
                api_request("DELETE", "/installation/token", token)
                print("Temporary token revoked.")
        except Exception:
            audit(agent, operation, repository, state["status"], **details)
            audit(agent, operation, repository, "revocation_failed", **details)
            raise IssueError(f"Result: {state['status']}. Token revocation failed.") from None
        else:
            audit(agent, operation, repository, state["status"], **details)


def _open_issue_with_title(token, endpoint, actor, title):
    """An open issue (not a PR) this App already opened with the same title, if any."""
    for page in range(1, 6):
        batch = api_request("GET", f"{endpoint}/issues", token, params={
            "state": "open", "creator": actor, "per_page": 100, "page": page,
        })
        for item in batch:
            if "pull_request" in item:
                continue
            if item["title"] == title and item["user"]["login"].casefold() == actor.casefold():
                return item
        if len(batch) < 100:
            return None
    return None


def create_issue(agent, project, title, body, labels=None, execute=False):
    identity, config, key_path, repository = _target(agent, project)
    if not title.strip() or "\n" in title or "\r" in title or len(title) > MAX_TITLE:
        raise IssueError(f"Use a nonempty, single-line title of at most {MAX_TITLE} characters.")
    if len(body) > MAX_BODY:
        raise IssueError(f"Keep the description under {MAX_BODY} characters.")
    labels = _checked_labels(labels)

    actor = identity["github_handle"]
    print(f"GitHub App: {actor}")
    print(f"Repository: {repository}")
    print(f"Issue: {title}")
    print(f"Labels: {', '.join(labels) if labels else '(none)'}")
    if body:
        print(body)
    if not execute:
        print("Local preview only. Use --execute for an in-scope issue.")
        return 0

    details = {"title": title, "labels": labels}

    def work(token, endpoint, state):
        existing = _open_issue_with_title(token, endpoint, actor, title)
        if existing:
            state["status"] = "already_open"
            print(f"Existing issue: https://github.com/{repository}/issues/{existing['number']}")
            return
        if labels:
            missing = [label for label in labels if not _label_exists(token, endpoint, label)]
            if missing:
                raise IssueError("These labels don't exist in the repository yet: " + ", ".join(missing)
                                 + ". Create them first with the labels command.")
        state["status"] = "unconfirmed"
        created = api_request("POST", f"{endpoint}/issues", token, json={
            "title": title, "body": body, "labels": labels,
        })
        number = created.get("number")
        if (
            type(number) is not int or number < 1 or "pull_request" in created
            or created.get("title") != title
            or created.get("user", {}).get("login", "").casefold() != actor.casefold()
        ):
            raise IssueError("GitHub returned an issue that doesn't match the request. Check GitHub before retrying.")
        state["status"] = "success"
        details["number"] = number
        print(f"Created issue: https://github.com/{repository}/issues/{number}")

    _with_token(agent, "issue.create", repository, config, key_path, details, work)
    return 0


def _label_exists(token, endpoint, name):
    try:
        api_request("GET", f"{endpoint}/labels/{quote(name, safe='')}", token)
        return True
    except RuntimeError as error:
        if str(error).startswith("GitHub API error 404:"):
            return False
        raise


def read_label_file(path):
    """A JSON list of {"name", "color", "description"} objects."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise IssueError("Could not read the label file as UTF-8 JSON.") from error
    if not isinstance(data, list) or not data or len(data) > 100:
        raise IssueError("The label file must be a JSON list of 1 to 100 labels.")
    labels = []
    for entry in data:
        if not isinstance(entry, dict):
            raise IssueError("Each label must be an object with name, color and description.")
        name = entry.get("name", "")
        color = str(entry.get("color", "")).lstrip("#")
        description = entry.get("description", "")
        if not isinstance(name, str) or not LABEL_NAME.fullmatch(name):
            raise IssueError(f"Invalid label name: {name!r}")
        if not LABEL_COLOR.fullmatch(color):
            raise IssueError(f"Label {name!r} needs a six-digit hex colour.")
        if not isinstance(description, str) or len(description) > 100 or "\n" in description:
            raise IssueError(f"Label {name!r} needs a single-line description of at most 100 characters.")
        labels.append({"name": name, "color": color.lower(), "description": description})
    return labels


def create_labels(agent, project, labels, execute=False):
    """Create the labels that don't exist yet. Existing labels are left exactly as they are."""
    identity, config, key_path, repository = _target(agent, project)
    print(f"GitHub App: {identity['github_handle']}")
    print(f"Repository: {repository}")
    for label in labels:
        print(f"  {label['name']}  #{label['color']}  {label['description']}")
    if not execute:
        print("Local preview only. Use --execute after getting approval. Existing labels are never changed.")
        return 0

    details = {"labels": [label["name"] for label in labels]}

    def work(token, endpoint, state):
        created, kept = [], []
        state["status"] = "unconfirmed"
        for label in labels:
            if _label_exists(token, endpoint, label["name"]):
                kept.append(label["name"])
                continue
            api_request("POST", f"{endpoint}/labels", token, json=label)
            created.append(label["name"])
        state["status"] = "success"
        details["created"] = created
        print(f"Created {len(created)} label(s); {len(kept)} already existed and were left as they are.")

    _with_token(agent, "labels.create", repository, config, key_path, details, work)
    return 0
