# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Fetch one GitHub branch without touching local branches or working files."""

from base64 import b64encode
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess


class FetchError(Exception):
    """A safe fetch failure."""


def git(workspace, *args, protocol="", settings=(), allow_missing=False):
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("GIT_", "GCM_", "GITHUB_"))
        and key.upper() not in {"GH_TOKEN", "GH_ENTERPRISE_TOKEN"}
    }
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL=protocol,
               GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_COUNT=str(len(settings)))
    for index, (key, value) in enumerate(settings):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    try:
        result = subprocess.run(["git", "-C", str(workspace), *args], env=env,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=240)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise FetchError(f"Git {args[0]} could not complete.") from error
    if result.returncode == 1 and allow_missing and not result.stderr:
        return ""
    if result.returncode:
        raise FetchError(f"Git {args[0]} failed. The cached branch was not updated by that command.")
    return result.stdout.strip()


@dataclass(frozen=True)
class FetchPlan:
    workspace: Path
    repository: str
    branch: str
    previous: str
    head: str
    pull: int = 0

    @property
    def remote(self):
        return f"https://github.com/{self.repository}.git"

    @property
    def tracking(self):
        if self.pull:
            return f"refs/remotes/origin/pr/{self.pull}"
        return f"refs/remotes/origin/{self.branch}"

    @property
    def source(self):
        return f"refs/pull/{self.pull}/head" if self.pull else f"refs/heads/{self.branch}"


def plan_fetch(workspace, repository, branch, pull=0):
    """Plan a default-branch fetch, or with pull a read-only copy of one PR's head."""
    if type(pull) is not int or pull < 0:
        raise FetchError("Use a positive pull request number.")
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository) or repository.split("/")[-1] in {".", ".."}:
        raise FetchError("Use a valid GitHub repository name.")
    workspace = workspace.resolve()
    if Path(git(workspace, "rev-parse", "--show-toplevel")).resolve() != workspace:
        raise FetchError("Choose the root of the assigned Git checkout.")
    git(workspace, "check-ref-format", f"refs/heads/{branch}")
    plan = FetchPlan(workspace, repository, branch, "", git(workspace, "rev-parse", "--verify", "HEAD^{commit}"), pull)
    actual = git(workspace, "remote", "get-url", "origin").removesuffix(".git")
    if actual.casefold() != plan.remote.removesuffix(".git").casefold():
        raise FetchError("The checkout origin does not match the configured GitHub repository.")
    if git(workspace, "symbolic-ref", "--quiet", plan.tracking, allow_missing=True):
        raise FetchError("The cached branch is a symbolic ref.")
    previous = git(workspace, "rev-parse", "--verify", "--quiet", plan.tracking, allow_missing=True)
    return FetchPlan(workspace, repository, branch, previous, plan.head, pull)


def fetch_options():
    return ("--no-tags", "--no-prune", "--no-recurse-submodules", "--no-write-fetch-head",
            "--no-auto-maintenance", "--no-write-commit-graph", "--refmap=")


def stage_fetch(plan, directory, token):
    """Download into an isolated Git repository while the read token is live."""
    transport = directory / "transport.git"
    git(directory, "init", "--bare", "--template=", str(transport))
    objects = Path(git(plan.workspace, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
    (transport / "objects" / "info" / "alternates").write_bytes((objects.as_posix() + "\n").encode("utf-8"))
    if plan.previous:
        git(transport, "update-ref", "refs/heads/cached", plan.previous)
    encoded = b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    settings = (
        ("credential.helper", ""), ("http.followRedirects", "false"), ("http.sslVerify", "true"),
        (f"http.{plan.remote}.extraHeader", f"Authorization: Basic {encoded}"),
    )
    git(transport, "fetch", *fetch_options(), plan.remote,
        f"{plan.source}:refs/heads/fetched", protocol="https", settings=settings)
    return transport


def update_cached_branch(plan, transport):
    """Import the fetched objects and update the tracking ref after revocation."""
    head = git(transport, "rev-parse", "--verify", "refs/heads/fetched^{commit}")
    # A PR head may be force-pushed; its cache ref is read-only, so it may move freely.
    if plan.previous and not plan.pull:
        try:
            git(transport, "merge-base", "--is-ancestor", plan.previous, head)
        except FetchError as error:
            raise FetchError("Remote branch history is no longer a fast-forward. The cached branch was left alone.") from error
    if plan.previous != head:
        git(plan.workspace, "fetch", *fetch_options(), str(transport), "refs/heads/fetched", protocol="file")
        git(plan.workspace, "update-ref", "--no-deref", plan.tracking, head, plan.previous or "0" * len(head))
    ahead, behind = git(plan.workspace, "rev-list", "--left-right", "--count", f"{plan.head}...{head}").split()
    return head, int(ahead), int(behind)
