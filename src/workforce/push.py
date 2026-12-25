# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Preview and, with operator approval, push one registered feature branch."""

from base64 import b64encode
from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from .auth import api_request
from .audit import audit, with_reason
from .status import create_token
from .session import assignment, check_git_attribution, git, select_project, verified_app_config, verified_workspace


class PushError(Exception):
    """A push failure safe to display to the operator."""


@dataclass(frozen=True)
class PushPlan:
    workspace: Path
    repository: str
    default: str
    branch: str
    head: str
    objects: Path

    @property
    def remote(self):
        return f"https://github.com/{self.repository}.git"

    @property
    def ref(self):
        return f"refs/heads/{self.branch}"


def private_path(path):
    parts = PurePosixPath(path.casefold()).parts
    forbidden_dirs = {"agents", "thoughts", "handoffs", "credentials", ".claude", ".codex", ".gemini"}
    name = parts[-1]
    return (
        bool(forbidden_dirs.intersection(parts[:-1]))
        or name in {"agents.md", "claude.md", "gemini.md", ".env"}
        or (name.startswith("handoff") and name.endswith(".md"))
        or name.endswith((".pem", ".pfx", ".p12"))
    )


def touches_workflows(plan):
    """GitHub refuses App pushes that change workflow files unless the token has Workflows write."""
    base = git(plan.workspace, "rev-parse", "--verify", f"refs/remotes/origin/{plan.default}")
    changed = git(plan.workspace, "diff", "--name-only", "-z", base, plan.head, "--", ".github/workflows/")
    return bool(changed.strip("\0\n"))


def check_private_paths(plan):
    base = git(plan.workspace, "rev-parse", "--verify", f"refs/remotes/origin/{plan.default}")
    snapshot = git(plan.workspace, "ls-tree", "-r", "--name-only", "-z", plan.head)
    outgoing = git(
        plan.workspace, "log", "--format=", "--name-only", "--diff-filter=ACMR",
        "-m", "-z", f"{base}..{plan.head}", "--",
    )
    if any(private_path(path.strip("\n")) for path in (snapshot + "\0" + outgoing).split("\0") if path.strip("\n")):
        raise PushError("Private or credential files are tracked in the branch or its outgoing history.")


def prepare_push(identity, target, config):
    workspace = verified_workspace(identity, target)
    if not config.get("git_name") or not config.get("git_email"):
        raise PushError("Configure this agent's Git attribution before pushing.")
    check_git_attribution(workspace, config["git_name"], config["git_email"])
    repository = target["repository"]
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository) or repository.split("/")[-1] in {".", ".."}:
        raise PushError("The registered GitHub repository is invalid.")
    branch = git(workspace, "symbolic-ref", "--short", "HEAD")
    default = target["default_branch"]
    if branch.casefold() in {default.casefold(), "main", "master", "head"}:
        raise PushError("Choose a feature branch in the assigned worktree.")
    head = git(workspace, "rev-parse", "--verify", "HEAD^{commit}")
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise PushError("Could not verify the selected Git commit.")
    objects = Path(git(workspace, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
    plan = PushPlan(workspace, repository, default, branch, head, objects)
    check_private_paths(plan)
    return plan


def isolated_git_env(protocol, settings=()):
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("GIT_", "GCM_", "GITHUB_"))
        and key.upper() not in {"GH_TOKEN", "GH_ENTERPRISE_TOKEN"}
    }
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_ALLOW_PROTOCOL=protocol,
        GIT_CONFIG_COUNT=str(len(settings)),
    )
    for index, (key, value) in enumerate(settings):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


def run_pre_push(plan, scratch):
    if git(plan.workspace, "status", "--porcelain", "--untracked-files=no"):
        raise PushError("Finish or move the uncommitted tracked changes so the hook checks the approved commit.")
    previous = git(plan.workspace, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{plan.branch}", missing_ok=True)
    checked = scratch / "refs.txt"
    checked.write_text(f"{plan.ref} {plan.head} {plan.ref} {previous or '0' * 40}\n", encoding="ascii")
    result = subprocess.run(
        ["git", "-C", str(plan.workspace), "hook", "run", "--ignore-missing",
         f"--to-stdin={checked}", "pre-push", "--", "origin", plan.remote],
        env=isolated_git_env("", (("credential.helper", ""),)), capture_output=True,
    )
    if result.returncode:
        raise PushError("The repository pre-push hook failed offline. Review its local checks before retrying.")


def send_commit(plan, scratch, token):
    # A bare temporary repository avoids worktree hooks and local URL rewrites
    # seeing the token. The approved pre-push hook ran separately without it.
    transport = scratch / "transport.git"
    setup = subprocess.run(
        ["git", "init", "--bare", "--template=", str(transport)],
        env=isolated_git_env(""), capture_output=True,
    )
    if setup.returncode:
        raise PushError("Could not initialize the temporary Git transport.")
    header = b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    settings = (
        ("credential.helper", ""),
        ("http.followRedirects", "false"),
        ("http.sslVerify", "true"),
        (f"http.{plan.remote}.extraHeader", f"Authorization: Basic {header}"),
    )
    env = isolated_git_env("https", settings)
    env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(plan.objects)
    sent = subprocess.run(
        ["git", "-C", str(transport), "push", "--porcelain", "--no-follow-tags",
         "--recurse-submodules=no", plan.remote, f"{plan.head}:{plan.ref}"],
        env=env, capture_output=True, timeout=240,
    )
    if sent.returncode:
        # Git's refusal lines carry no credentials (the token travels in a header).
        output = (sent.stdout + sent.stderr).decode("utf-8", "replace")
        reasons = [line.strip() for line in output.splitlines()
                   if "rejected" in line or "refusing" in line or line.startswith(("!", "error:"))]
        detail = f" GitHub said: {' / '.join(reasons[:3])[:400]}" if reasons else ""
        raise PushError(f"GitHub did not confirm the push. Check the remote branch before retrying.{detail}")


def push_policy(project):
    """Read push rules from the registry. Default-branch and force pushes are never allowed."""
    _, registry = select_project(project)
    policy = registry.get("policy", {})
    if policy.get("allow_direct_default_branch_push") or policy.get("allow_force_push"):
        raise PushError("Workforce never pushes to the default branch or force-pushes. Fix the registry policy.")
    # Missing or anything but an explicit false keeps the terminal prompt.
    return policy.get("require_push_approval", True) is not False


def push_branch(agent, project, execute=False, draft_pr=0):
    if draft_pr < 0:
        raise PushError("Use a positive pull request number for --draft-pr.")
    if draft_pr:
        from .autonomy import allow_draft_pr_fast_forward, autonomous_agents
        if agent not in autonomous_agents() or not allow_draft_pr_fast_forward():
            raise PushError("Draft PR fast-forward is disabled in workforce.json.")
    identity, target = assignment(agent, project)
    config, key_path = verified_app_config(agent, identity, target)
    plan = prepare_push(identity, target, config)
    terminal_approval = push_policy(project)
    print(f"GitHub App: {identity['github_handle']}")
    print(f"Repository: {plan.repository}")
    print(f"Branch: {plan.branch}")
    print(f"Commit: {plan.head}")
    if draft_pr:
        print(f"Draft PR: #{draft_pr} (fast-forward only)")
    print(f"Worktree: {plan.workspace}")
    if not execute:
        if terminal_approval:
            print("Local preview only. Use --execute in your terminal for the approval prompt.")
        else:
            label = f"fast-forward open draft PR #{draft_pr}" if draft_pr else "push your own verified feature branch"
            print(f"Local preview only. Use --execute to {label}.")
        return 0
    details = {"branch": plan.branch, "commit": plan.head,
               "approval": "terminal" if terminal_approval else "own-branch"}
    if draft_pr:
        details["draft_pr"] = draft_pr
        details["draft_pr_ff"] = True
    if terminal_approval:
        if not sys.stdin.isatty():
            raise PushError("Push approval requires an interactive terminal.")
        phrase = f"PUSH {plan.head[:12]}"
        try:
            approval = input(f"Confirm lane overlap and privacy review, then type {phrase} to approve: ")
        except EOFError as error:
            audit(agent, "git.push", plan.repository, "cancelled", **details)
            raise PushError("Push cancelled without approval.") from error
        if approval.strip() != phrase:
            audit(agent, "git.push", plan.repository, "cancelled", **details)
            print("Push cancelled.")
            return 0

    token = None
    status = "failed"
    audit(agent, "git.push", plan.repository, "started", **details)
    try:
        with TemporaryDirectory(prefix="workforce-push-") as directory:
            scratch = Path(directory)
            if prepare_push(identity, target, config) != plan:
                raise PushError("The worktree changed after the preview. Run another preview.")
            run_pre_push(plan, scratch)
            if prepare_push(identity, target, config) != plan:
                raise PushError("The branch changed during pre-push checks. Run another preview.")
            repo = plan.repository.split("/")[-1]
            scopes = {"metadata": "read", "contents": "write"}
            if draft_pr:
                scopes["pull_requests"] = "read"
            if touches_workflows(plan):
                scopes["workflows"] = "write"
            token = create_token(config, key_path, repo, scopes, verify_identity=True)
            live = api_request("GET", f"/repos/{plan.repository}", token)
            if live["full_name"].casefold() != plan.repository.casefold() or live["default_branch"].casefold() != plan.default.casefold():
                raise PushError("GitHub reported a different repository or default branch.")
            from .autonomy import _remote_branch_sha, own_branch, running, verified_draft_pr
            from .team import check_push
            previous = own_branch(plan, agent, config, token, draft_pr=draft_pr)
            if previous == plan.head:
                raise PushError("This exact head is already pushed.")
            if draft_pr:
                details["previous_commit"] = previous
            base = previous or f"refs/remotes/origin/{plan.default}"
            paths = git(plan.workspace, "diff", "--name-only", "-z", base, plan.head).strip("\0").split("\0")
            check_push(project, agent, [p for p in paths if p])
            running()
            if draft_pr:
                live_sha = _remote_branch_sha(plan.repository, plan.branch, token)
                if live_sha != previous:
                    raise PushError(f"PR #{draft_pr} head changed during checks. Fetch and retry.")
                verified_draft_pr(plan, draft_pr, previous, token)
            status = "unconfirmed"
            send_commit(plan, scratch, token)
            status = "success"
    except subprocess.TimeoutExpired as error:
        raise PushError("The push timed out. Check the remote branch before retrying.") from error
    finally:
        details = with_reason(details)
        try:
            if token is not None:
                api_request("DELETE", "/installation/token", token)
        except Exception:
            audit(agent, "git.push", plan.repository, status, **details)
            audit(agent, "git.push", plan.repository, "revocation_failed", **details)
            raise PushError(f"Push result: {status}. Token revocation failed.") from None
        else:
            audit(agent, "git.push", plan.repository, status, **details)
    print(f"Verified push of {plan.head[:12]} to {plan.branch}. Temporary token revoked.")
    return 0
