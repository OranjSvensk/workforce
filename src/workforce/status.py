# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Read pull request and branch CI status with short-lived, read-only tokens."""

import json
import re

from .audit import audit, with_reason
from .auth import api_request, generate_jwt, verify_installation
from .session import SessionError, assignment, verified_app_config


class PullRequestReadError(Exception):
    """A safe, actionable error from a status read."""


def create_token(config, key_path, repository, permissions, *, verify_identity=False):
    """Generate a temporary, operation-specific token."""
    if "write" in permissions.values():
        from .autonomy import running
        running()
    signed_jwt = generate_jwt(config, key_path)
    if verify_identity:
        verify_installation(config, signed_jwt)
    installation_id = config["installation_id"]

    result = api_request(
        "POST",
        f"/app/installations/{installation_id}/access_tokens",
        signed_jwt,
        json={
            "repositories": [repository],
            "permissions": permissions,
        },
    )

    return result["token"]


def commit_check_runs(commit_endpoint, token):
    """Read every latest check run for one commit, page by page."""
    runs = []
    page = 1
    while True:
        result = api_request(
            "GET",
            f"{commit_endpoint}/check-runs",
            token,
            params={"filter": "latest", "per_page": 100, "page": page},
        )
        page_runs = result["check_runs"]
        runs.extend(
            {
                "name": run["name"],
                "app": (run.get("app") or {}).get("slug"),
                "status": run["status"],
                "conclusion": run["conclusion"],
            }
            for run in page_runs
        )
        if len(page_runs) < 100 or len(runs) >= result["total_count"]:
            return runs
        page += 1


def pull_request_status(endpoint, full_name, number, token):
    """Read PR state and CI signals for the exact head SHA in the base repository."""
    try:
        pr = api_request("GET", f"{endpoint}/pulls/{number}", token)
        head = pr["head"]
        if (
            str(pr["number"]) != number
            or pr["base"]["repo"]["full_name"].casefold() != full_name.casefold()
            or not re.fullmatch(r"[0-9a-fA-F]{40}", head["sha"])
        ):
            raise PullRequestReadError("GitHub returned an unexpected pull request or head SHA.")

        commit_endpoint = f"{endpoint}/commits/{head['sha']}"
        runs = commit_check_runs(commit_endpoint, token)
        combined = api_request(
            "GET", f"{commit_endpoint}/status", token, params={"per_page": 1}
        )
    except RuntimeError as error:
        # api_request reports only the HTTP status, method and validated endpoint.
        raise PullRequestReadError(str(error)) from error

    status_count = combined["total_count"]
    return {
        "repository": full_name,
        "number": pr["number"],
        "title": pr["title"],
        "url": pr["html_url"],
        "state": pr["state"],
        "draft": pr["draft"],
        "merged": pr["merged"],
        "base_branch": pr["base"]["ref"],
        "head_branch": head["ref"],
        "head_repository": (head.get("repo") or {}).get("full_name"),
        "head_sha": head["sha"],
        "ci": {
            "scope": "Head commit signals visible in the registered base repository",
            "check_runs": runs,
            "commit_status": {
                "state": combined["state"] if status_count else None,
                "count": status_count,
            },
        },
    }


def branch_ci_status(endpoint, full_name, branch, token):
    """Read CI signals for the commit at the tip of the registered default branch.

    The combined-status call resolves the branch to one exact SHA, and the check
    runs are then read for that SHA, so both halves describe the same commit
    even if the branch moves between the two calls.
    """
    try:
        combined = api_request(
            "GET", f"{endpoint}/commits/{branch}/status", token, params={"per_page": 1}
        )
        sha = combined.get("sha") or ""
        if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            raise PullRequestReadError("GitHub returned an unexpected branch head SHA.")
        runs = commit_check_runs(f"{endpoint}/commits/{sha}", token)
    except RuntimeError as error:
        raise PullRequestReadError(str(error)) from error

    status_count = combined["total_count"]
    return {
        "repository": full_name,
        "branch": branch,
        "head_sha": sha,
        "url": f"https://github.com/{full_name}/commit/{sha}",
        "ci": {
            "scope": "Latest signals on the default branch's head commit",
            "check_runs": runs,
            "commit_status": {
                "state": combined["state"] if status_count else None,
                "count": status_count,
            },
        },
    }


def read_status(agent, project, number=None):
    """Print one PR's state and checks, or the default branch's checks, as JSON."""
    identity, target = assignment(agent, project)
    config, key_path = verified_app_config(agent, identity, target)
    if number is not None and not re.fullmatch(r"[1-9][0-9]{0,9}", str(number)):
        raise SessionError("Use a positive pull request number.")
    repository = target["repository"]
    operation = "pull_request.read" if number else "branch_ci.read"
    permissions = {"metadata": "read", "checks": "read", "statuses": "read"}
    if number:
        permissions["pull_requests"] = "read"
    audit(agent, operation, repository, "started")
    token, status, details = None, "failed", {}
    try:
        token = create_token(config, key_path, repository.split("/")[1], permissions, verify_identity=True)
        endpoint = f"/repos/{repository}"
        found = (pull_request_status(endpoint, repository, str(number), token) if number
                 else branch_ci_status(endpoint, repository, target["default_branch"], token))
        status = "success"
    finally:
        details = with_reason(details)
        try:
            if token is not None:
                api_request("DELETE", "/installation/token", token)
        except Exception:
            status = "revocation_failed"
            raise SessionError("Token revocation failed. It expires within an hour.") from None
        finally:
            audit(agent, operation, repository, status, **details)
    print(json.dumps(found, indent=2))
    return 0
