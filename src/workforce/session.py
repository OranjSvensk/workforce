# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Look up projects and agents, and check each agent's worktree and Git identity."""

import json
import os
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile

from .auth import AGENTS, CREDENTIALS, ROOT, load_config, verify_agent_config


class SessionError(Exception):
    """A workspace or session error safe to display to the owner."""


def select_project(project=None):
    with (ROOT / "workforce.json").open(encoding="utf-8-sig") as file:
        registry = json.load(file)
    projects = {key: value for key, value in registry.get("projects", {}).items()
                if value.get("enabled", True) is not False}
    if project is None:
        if len(projects) != 1:
            raise SessionError("Specify a registered project.")
        project = next(iter(projects))
    if project in registry.get("projects", {}) and project not in projects:
        raise SessionError("This project is switched off in workforce.json.")
    if project not in projects:
        raise SessionError("Choose a registered project.")
    return project, registry


def assignment(agent, project):
    project, registry = select_project(project)
    identity = registry.get("agents", {}).get(agent)
    target = registry["projects"][project]
    if not identity:
        raise SessionError("Choose a registered agent and project.")
    workspace = target.get("workspaces", {}).get(agent)
    return {**identity, "workspace": workspace}, target


def _clean_git_env():
    # Keep inherited repository selectors from redirecting worktree writes.
    env = os.environ.copy()
    for key in list(env):
        normalized = key.upper()
        if normalized in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CONFIG"} or normalized.startswith("GIT_CONFIG_"):
            del env[key]
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    return env


def git(workspace, *args, missing_ok=False):
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(workspace), *args],
        env=_clean_git_env(), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode == 1 and missing_ok and not result.stderr:
        return ""
    if result.returncode:
        raise SessionError(f"Git could not complete {args[0]} in the registered worktree.")
    return result.stdout.strip()


def verified_workspace(identity, target):
    if not identity.get("workspace"):
        raise SessionError("This agent has no assigned workspace.")
    workspace = Path(identity["workspace"]).resolve()
    primary = Path(target["primary_workspace"]).resolve()
    excluded = {Path(path).resolve() for path in target.get("excluded_workspaces", [])}
    if workspace == primary or workspace in excluded:
        raise SessionError("This command requires an assigned, linked agent worktree.")
    if Path(git(workspace, "rev-parse", "--show-toplevel")).resolve() != workspace:
        raise SessionError("Git did not resolve to the registered workspace.")
    common = git(workspace, "rev-parse", "--path-format=absolute", "--git-common-dir")
    primary_common = git(primary, "rev-parse", "--path-format=absolute", "--git-common-dir")
    common_dir = Path(common).resolve()
    if common_dir != Path(primary_common).resolve():
        raise SessionError("The workspace does not share Git data with the registered project.")
    expected_remote = f"https://github.com/{target['repository']}"
    origin = git(workspace, "remote", "get-url", "origin").removesuffix(".git")
    if origin.casefold() != expected_remote.casefold():
        raise SessionError("The worktree's origin does not match the registered GitHub repository.")
    if git(workspace, "config", "--local", "--bool", "--get", "extensions.worktreeConfig", missing_ok=True) != "true":
        raise SessionError("Worktree-specific Git configuration is unavailable.")
    return workspace


def verified_app_config(agent, identity, target):
    try:
        config, key_path = load_config(agent)
    except FileNotFoundError as error:
        raise SessionError("Complete App onboarding for this agent first.") from error
    allowlist = {f"{config['organization']}/{repo}".casefold() for repo in config["repositories"]}
    if config["handle"].casefold() != identity["github_handle"].casefold() or target["repository"].casefold() not in allowlist:
        raise SessionError("The configured App or repository does not match the registry.")
    return config, key_path


def check_git_attribution(workspace, name, email):
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        effective = git(workspace, "var", var)
        if not effective.startswith(f"{name} <{email}> "):
            raise SessionError("Effective Git attribution differs from the worktree settings. Check Git identity overrides.")


def configure_git(agent, project):
    identity, target = assignment(agent, project)
    workspace = verified_workspace(identity, target)
    config_path = CREDENTIALS / AGENTS[agent] / "config.json"
    if not config_path.is_file():
        raise SessionError("Complete App onboarding for this agent first.")
    before = config_path.stat()
    config, key_path = verified_app_config(agent, identity, target)
    try:
        scoped = {**config, "repositories": [target["repository"].split("/", 1)[1]]}
        bot_id = verify_agent_config(scoped, key_path, resolve_bot=True)
    except RuntimeError as error:
        raise SessionError(str(error)) from error
    # The Git name is the App's login, because GitHub compares it with the PR author
    # when it squash-merges and adds a co-author line if the two differ.
    name = identity["github_handle"]
    email = f"{bot_id}+{name}@users.noreply.github.com"
    attribution = {"git_name": name, "git_email": email, "bot_user_id": bot_id}
    worktree_values = {"user.name": name, "user.email": email}
    for key, value in attribution.items():
        if config.get(key) not in (None, value):
            raise SessionError("Saved Git attribution differs from the verified App identity.")
    for key, value in worktree_values.items():
        if git(workspace, "config", "--worktree", "--get-all", key, missing_ok=True) not in ("", value):
            raise SessionError("Existing worktree attribution differs from the verified identity.")

    # Each Git setting can be retried independently if the setup is interrupted.
    for key, value in worktree_values.items():
        git(workspace, "config", "--worktree", key, value)
    check_git_attribution(workspace, name, email)

    staged = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=config_path.parent, delete=False) as file:
            staged = Path(file.name)
            json.dump({**config, **attribution}, file, indent=2)
            file.write("\n")
        current = config_path.stat()
        if (current.st_size, current.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise SessionError("The App configuration changed during setup. Run the command again.")
        staged.replace(config_path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    print(f"Verified Git author and committer: {name} <{email}>")
    print(f"Worktree: {workspace}")


def show_workspace(agent, project):
    identity, target = assignment(agent, project)
    workspace = verified_workspace(identity, target)
    print(f"Agent: {identity['name']}")
    print(f"Role: {target.get('roles', {}).get(agent, 'None set')}")
    print(f"Repository: {target['repository']}")
    print(f"Workspace: {workspace}")
    print(f"Branch: {git(workspace, 'rev-parse', '--abbrev-ref', 'HEAD')}")
