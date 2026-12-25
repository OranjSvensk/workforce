# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Open a draft PR from an exact, already-pushed feature commit."""

import re
from urllib.parse import quote

from .auth import api_request
from .audit import audit, with_reason
from .status import create_token
from .session import assignment, git, verified_app_config, verified_workspace


class DraftPullError(Exception):
    """An operator-facing draft PR error."""


def verified_number(pr, repository, actor, branch, base, sha):
    number = pr["number"]
    if (
        type(number) is not int or number < 1
        or pr["draft"] is not True or pr["state"] != "open"
        or pr["user"]["login"].casefold() != actor.casefold()
        or pr["head"]["ref"] != branch or pr["head"]["sha"] != sha
        or pr["base"]["ref"] != base
        or pr["head"]["repo"]["full_name"].casefold() != repository.casefold()
        or pr["base"]["repo"]["full_name"].casefold() != repository.casefold()
    ):
        raise DraftPullError("The existing or returned PR did not match the draft, actor, branch, and commit. Check GitHub before retrying.")
    return number


def draft_pull_request(agent, project, branch, sha, title, body, execute=False):
    identity, target = assignment(agent, project)
    workspace = verified_workspace(identity, target)
    config, key_path = verified_app_config(agent, identity, target)
    repository = target["repository"]
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository) or repository.split("/")[-1] in {".", ".."}:
        raise DraftPullError("Invalid registered GitHub repository.")
    base = target["default_branch"]
    if branch.casefold() in {base.casefold(), "main", "master", "head"}:
        raise DraftPullError("Choose a feature branch.")
    git(workspace, "check-ref-format", f"refs/heads/{branch}")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise DraftPullError("Provide the full approved commit SHA.")
    if git(workspace, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}") != sha:
        raise DraftPullError("The local feature branch does not match the requested commit.")
    if not title.strip() or "\n" in title or "\r" in title:
        raise DraftPullError("Use a nonempty, single-line PR title.")

    actor = identity["github_handle"]
    print(f"GitHub App: {actor}")
    print(f"Repository: {repository}")
    print(f"Draft PR: {branch} into {base} at {sha}")
    print(f"Title: {title}")
    if body:
        print(body)
    if not execute:
        print("Local preview only. Use --execute for your verified branch.")
        return 0

    from .autonomy import last_push, running
    running()
    prior = last_push(repository, branch)
    if not prior or prior["agent"]!=agent or prior["commit"]!=sha:
        raise DraftPullError("Draft requires your verified Workforce push at this SHA.")
    operation = "pull_request.create_draft"
    details = {"branch": branch, "commit": sha}
    audit(agent, operation, repository, "started", **details)
    token = None
    status = "failed"
    endpoint = f"/repos/{repository}"
    owner, repo = repository.split("/")
    try:
        token = create_token(config, key_path, repo, {
            "metadata": "read", "contents": "read", "pull_requests": "write",
        }, verify_identity=True)
        info = api_request("GET", endpoint, token)
        if info["full_name"].casefold() != repository.casefold() or info["default_branch"] != base:
            raise DraftPullError("GitHub reported a different repository or default branch.")
        ref = api_request("GET", f"{endpoint}/git/ref/heads/{quote(branch, safe='/')}", token)
        if ref["ref"] != f"refs/heads/{branch}" or ref["object"]["sha"] != sha:
            raise DraftPullError("The remote feature branch moved. Review its new head before opening a PR.")
        existing = api_request("GET", f"{endpoint}/pulls", token, params={
            "state": "open", "head": f"{owner}:{branch}", "base": base, "per_page": 2,
        })
        if existing:
            if len(existing) != 1:
                raise DraftPullError("Multiple open PRs match this branch. Review them in GitHub.")
            number = verified_number(existing[0], repository, actor, branch, base, sha)
            status = "already_open"
            print(f"Existing draft PR: https://github.com/{repository}/pull/{number}")
        else:
            status = "unconfirmed"
            created = api_request("POST", f"{endpoint}/pulls", token, json={
                "title": title, "body": body, "head": branch, "base": base, "draft": True,
            })
            number = verified_number(created, repository, actor, branch, base, sha)
            status = "success"
            print(f"Created draft PR: https://github.com/{repository}/pull/{number}")
    except RuntimeError as error:
        raise DraftPullError(str(error)) from error
    finally:
        details = with_reason(details)
        try:
            if token is not None:
                api_request("DELETE", "/installation/token", token)
                print("Temporary token revoked.")
        except Exception:
            audit(agent, operation, repository, status, **details)
            audit(agent, operation, repository, "revocation_failed", **details)
            raise DraftPullError(f"Draft PR result: {status}. Token revocation failed.") from None
        else:
            audit(agent, operation, repository, status, **details)
    return 0
