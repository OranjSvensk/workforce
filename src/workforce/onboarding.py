# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Prepare and verify an owner-created GitHub App for a Workforce agent."""

import json
import os
import re
from tempfile import NamedTemporaryFile

from .auth import AGENTS, CREDENTIALS, load_config, verify_agent_config
from .session import assignment, select_project


class OnboardingError(Exception):
    """An onboarding problem safe to display without credential details."""


def onboard_agent(agent, project, app_id=None, client_id=None, installation_id=None, authorize_project=False):
    """Show the setup target or verify and save a new agent configuration."""
    identity, project_record, _ = assignment(agent, project)
    repository = project_record.get("repository", "")
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository) or repository.split("/")[-1] in {".", ".."}:
        raise OnboardingError("Select a registered agent and project with a GitHub repository.")
    organization, repo_name = repository.split("/")
    _, registry = select_project(project)
    if organization.casefold() != registry["organization"].casefold():
        raise OnboardingError("The registered project belongs to a different organization.")

    directory = CREDENTIALS / AGENTS[agent]
    config_path = directory / "config.json"
    handle = identity["github_handle"]
    slug = handle.removesuffix("[bot]")
    if not re.fullmatch(r"[a-zA-Z0-9-]+", slug) or slug == handle:
        raise OnboardingError("The agent's expected GitHub App handle is invalid.")
    key_path = directory / f"{slug}.pem"

    if authorize_project:
        if any(value is not None for value in (app_id, client_id, installation_id)):
            raise OnboardingError("Use the existing App or register a new App with its IDs.")
        if not config_path.is_file():
            raise OnboardingError("Register this agent's GitHub App first.")
        before = config_path.stat()
        config, saved_key = load_config(agent)
        if config["handle"].casefold() != handle.casefold() or config["organization"].casefold() != organization.casefold():
            raise OnboardingError("The existing App or its installation account does not match the registry.")
        if repo_name.casefold() in {item.casefold() for item in config["repositories"]}:
            print(f"{repository} is already allowed for {handle}.")
            return
        if saved_key.resolve().parent != directory.resolve() or not saved_key.is_file():
            raise OnboardingError("The registered App key is outside its local key folder or missing.")
        try:
            verify_agent_config({**config, "repositories": [repo_name]}, saved_key, permissions=ONBOARDING_PERMISSIONS)
        except RuntimeError as error:
            raise OnboardingError(str(error)) from error
        updated = {**config, "repositories": [*config["repositories"], repo_name]}
        save_config(config_path, updated, before=before)
        print(f"Verified and added {repository} to the existing App's allowlist.")
        return

    if all(value is None for value in (app_id, client_id, installation_id)):
        print(f"Agent: {identity['name']} ({identity['provider']})")
        print(f"GitHub App slug: {slug}")
        print(f"Repository: {repository}")
        print(f"Workspace: {identity.get('workspace') or 'Pending assignment'}")
        if config_path.exists():
            print(f"Use 'auth {agent} {project}' for an existing assignment.")
            print(f"After granting the App access on GitHub, use 'onboard {agent} {project} --authorize-project' for an additional repo.")
        else:
            print(f"Place the App key locally at: {key_path}")
            print("Give the App Contents, Issues and Pull requests (read/write), and")
            print("Actions, Checks, Commit statuses and Metadata (read-only).")
            print("Workforce uses a narrower read-only token for onboarding.")
            print("Install only on the registered repository. Keep webhook and user authorization off.")
            print("Provide the App ID, Client ID and installation ID to finish onboarding.")
        return

    if app_id is None or installation_id is None or client_id is None:
        raise OnboardingError("Provide --app-id, --client-id and --installation-id together.")
    if (
        app_id < 1
        or installation_id < 1
        or not re.fullmatch(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*", client_id)
    ):
        raise OnboardingError("Use the IDs shown in the GitHub App settings and installation.")
    if config_path.exists():
        raise OnboardingError("Agent configuration already exists. Use auth to verify it.")
    if not key_path.exists() and not key_path.is_symlink():
        key_path = directory / "github-app.pem"
    if (
        not key_path.is_file()
        or directory.resolve().parent != CREDENTIALS.resolve()
        or key_path.resolve() != directory.resolve() / key_path.name
    ):
        raise OnboardingError("Place the GitHub-generated key directly in the agent's local key folder.")

    config = {
        "name": identity["name"],
        "provider": identity["provider"],
        "organization": organization,
        "handle": handle,
        "repositories": [repo_name],
        "app_id": app_id,
        "client_id": client_id,
        "installation_id": installation_id,
        "private_key": key_path.name,
    }
    try:
        verify_agent_config(
            config,
            key_path,
            permissions=ONBOARDING_PERMISSIONS,
        )
    except RuntimeError as error:
        # The authenticator emits only validated identity errors and HTTP status information.
        raise OnboardingError(str(error)) from error

    save_config(config_path, config)
    print("Verified App configuration saved. Worktree Git attribution is still pending.")


ONBOARDING_PERMISSIONS = dict.fromkeys(("metadata", "contents", "pull_requests", "checks", "statuses"), "read")


def save_config(config_path, config, before=None):
    staged = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=config_path.parent, delete=False) as file:
            staged = config_path.parent / os.path.basename(file.name)
            json.dump(config, file, indent=2)
            file.write("\n")
        if before is not None:
            current = config_path.stat()
            if (current.st_size, current.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                raise OnboardingError("The App configuration changed during verification. Try again.")
            staged.replace(config_path)
        elif os.name == "nt":
            staged.rename(config_path)
        else:
            os.link(staged, config_path)
    except FileExistsError as error:
        raise OnboardingError("An agent configuration already exists.") from error
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
