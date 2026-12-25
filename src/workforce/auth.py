# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Sign in as a GitHub App. Keys and tokens are never printed or saved."""

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

import jwt
import requests


# Holds workforce.json, credentials/ and logs/. Keep it out of any repository.
ROOT = Path(os.environ.get("WORKFORCE_HOME") or Path.home() / ".workforce").resolve()
CREDENTIALS = ROOT / "credentials"
API_URL = "https://api.github.com"

def registered_agents():
    """Agents in workforce.json. An unreadable registry gives none, so commands refuse."""
    try:
        with (ROOT / "workforce.json").open(encoding="utf-8-sig") as file:
            agents = json.load(file).get("agents", {})
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in agents.items() if re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", key)}


def credential_folder(identity):
    """'Ada Birch' keeps its App files in credentials/ada-birch."""
    return re.sub(r"[^a-z0-9]+", "-", identity["name"].casefold()).strip("-")


REGISTRY_AGENTS = registered_agents()
AGENTS = {key: credential_folder(value) for key, value in REGISTRY_AGENTS.items()}


def load_config(agent):
    """Load the selected agent's configuration."""
    directory = CREDENTIALS / AGENTS[agent]

    with open(directory / "config.json", encoding="utf-8-sig") as file:
        config = json.load(file)

    key_path = directory / config["private_key"]
    return config, key_path


def generate_jwt(config, key_path):
    """Create a signed GitHub App authentication token."""
    private_key = key_path.read_text(encoding="utf-8")
    now = int(time.time())

    payload = {
        "iat": now - 60,
        "exp": now + 540,
        "iss": config["client_id"],
    }

    return jwt.encode(payload, private_key, algorithm="RS256")


def api_request(method, endpoint, token, **kwargs):
    """Send an authenticated request to GitHub."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    with requests.Session() as session:
        session.trust_env = False
        response = session.request(
            method, f"{API_URL}{endpoint}", headers=headers,
            timeout=30, allow_redirects=False, **kwargs,
        )

    if not 200 <= response.status_code < 300:
        raise RuntimeError(
            f"GitHub API error {response.status_code}: "
            f"{method} {endpoint}"
        )

    return response.json() if response.content else {}


def verify_installation(config, signed_jwt):
    """Verify the GitHub App and its organization before minting a token."""
    # Confirm the application's actual identity.
    app = api_request("GET", "/app", signed_jwt)

    if str(app["id"]) != str(config["app_id"]):
        raise RuntimeError("Application ID mismatch")

    handle = f"{app['slug']}[bot]"

    if handle.lower() != config["handle"].lower():
        raise RuntimeError("Application handle mismatch")

    print(f"[OK] GitHub App verified: {handle}")

    # Verify the installation belongs to the registered organization.
    installation_id = config["installation_id"]
    endpoint = f"/app/installations/{installation_id}"

    installation = api_request("GET", endpoint, signed_jwt)

    if installation["account"]["login"].lower() != config["organization"].lower():
        raise RuntimeError("Installation organization mismatch")

    print("[OK] Organization installation verified")
    return installation


def verify_agent_config(config, key_path, *, permissions=None, resolve_bot=False):
    """Verify a complete App configuration before it is used or saved."""
    print(f"Agent: {config['name']}")
    print(f"Provider: {config['provider']}")
    print(f"Organization: {config['organization']}\n")

    signed_jwt = generate_jwt(config, key_path)
    print("[OK] Signed JWT generated")
    installation = verify_installation(config, signed_jwt)
    installation_id = config["installation_id"]
    endpoint = f"/app/installations/{installation_id}"

    if permissions is None:
        permissions = {"contents": "read", "metadata": "read"}

    # Request a repository-scoped, read-only test token.
    result = api_request(
        "POST",
        f"{endpoint}/access_tokens",
        signed_jwt,
        json={
            "repositories": config["repositories"],
            "permissions": permissions,
        },
    )

    token = result["token"]
    bot_id = None

    try:
        print("[OK] Temporary installation token generated")
        print(f"Token expiration: {result['expires_at']}")

        # Confirm repository access.
        for repository in config["repositories"]:
            owner = config["organization"]

            repo = api_request(
                "GET",
                f"/repos/{owner}/{repository}",
                token,
            )
            if repo["full_name"].casefold() != f"{owner}/{repository}".casefold():
                raise RuntimeError("Repository identity mismatch")

            print(f"[OK] Repository accessible: {repo['full_name']}")
            print(f"     Default branch: {repo['default_branch']}")

        if resolve_bot:
            handle = config["handle"]
            user = api_request("GET", f"/users/{quote(handle, safe='')}", token)
            if (
                user["login"].casefold() != handle.casefold()
                or user["type"] != "Bot"
                or type(user["id"]) is not int
                or user["id"] <= 0
            ):
                raise RuntimeError("GitHub bot user identity mismatch")
            bot_id = user["id"]

        # Display permissions granted to the installation.
        print("\nInstalled permissions:")

        for permission, access in sorted(
            installation["permissions"].items()
        ):
            print(f"  {permission}: {access}")

    finally:
        # Revoke the test token when finished.
        api_request("DELETE", "/installation/token", token)
        print("\n[OK] Temporary test token revoked")

    print("\n=== AUTHENTICATION SUCCESSFUL ===")
    print(f"{config['name']} is authenticated.")
    print("No repository files were modified.")
    return bot_id
