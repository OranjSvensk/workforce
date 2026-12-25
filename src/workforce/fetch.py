# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Fetch the registered default branch for an assigned project."""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .auth import api_request
from .git_fetch import FetchError, plan_fetch, stage_fetch, update_cached_branch
from .audit import audit, with_reason
from .status import create_token
from .session import assignment, select_project, verified_app_config, verified_workspace


def fetch_policy(project):
    """Read fetch approval rule from the registry. Defaults to no terminal prompt unless set true."""
    _, registry = select_project(project)
    policy = registry.get("policy", {})
    return policy.get("require_fetch_approval", False) is True


def fetch_branch(agent, project, execute=False, pull=0):
    identity, target = assignment(agent, project)
    workspace = verified_workspace(identity, target)
    config, key_path = verified_app_config(agent, identity, target)
    plan = plan_fetch(workspace, target["repository"], target["default_branch"], pull or 0)
    terminal_approval = fetch_policy(project)
    print(f"GitHub App: {identity['github_handle']}")
    print(f"Repository: {plan.repository}")
    print(f"Cached ref: {plan.tracking} ({plan.previous or 'none'})")
    if not execute:
        if terminal_approval:
            print("Local preview only. Use --execute for the download approval prompt.")
        else:
            print("Local preview only. Use --execute to refresh the cached "
                  + (f"copy of PR #{plan.pull}." if plan.pull else "default branch."))
        return 0
    details = {"branch": plan.branch, "approval": "terminal" if terminal_approval else "none"}
    if plan.pull:
        details = {"pull": plan.pull, "approval": details["approval"]}
    operation = "git.fetch"
    if terminal_approval:
        if not sys.stdin.isatty():
            raise FetchError("Fetch approval requires an interactive terminal.")
        phrase = f"FETCH {project} " + (f"PR {plan.pull}" if plan.pull else plan.branch)
        try:
            approved = input(f"Type {phrase} to approve this download: ").strip()
        except EOFError as error:
            raise FetchError("Fetch cancelled without approval.") from error
        if approved != phrase:
            audit(agent, operation, plan.repository, "cancelled", **details)
            print("Fetch cancelled.")
            return 0
    audit(agent, operation, plan.repository, "started", **details)
    status = "failed"
    try:
        with TemporaryDirectory(prefix="workforce-fetch-") as directory:
            token = create_token(config, key_path, plan.repository.split("/", 1)[1],
                                 {"metadata": "read", "contents": "read"}, verify_identity=True)
            try:
                info = api_request("GET", f"/repos/{plan.repository}", token)
                if info["full_name"].casefold() != plan.repository.casefold() or (
                        not plan.pull and info["default_branch"] != plan.branch):
                    raise FetchError("GitHub reported a different repository or default branch.")
                transport = stage_fetch(plan, Path(directory), token)
            finally:
                try:
                    api_request("DELETE", "/installation/token", token)
                except Exception as error:
                    status = "revocation_failed"
                    raise FetchError("Token revocation failed. The cached branch was left alone.") from error
            head, ahead, behind = update_cached_branch(plan, transport)
            details["commit"] = head
            status = "success"
    finally:
        audit(agent, operation, plan.repository, status, **with_reason(details))
    print(f"Cached {plan.tracking} at {head[:12]}.")
    print(f"Compared with the local HEAD at preview: ahead {ahead}, behind {behind}.")
    return 0
