"""Open an agent's real app in its own folder, with the request ready to paste."""

import os
import shutil
import subprocess

from .chat import app_for, child_env
from .session import SessionError


def request_text(registry, agent, project, text):
    identity, target = registry["agents"][agent], registry["projects"][project]
    intro = str(registry.get("work_intro") or "").strip()
    role = target.get("roles", {}).get(agent)
    start = f"You are {identity['name']}, working on {project}.{f' Your role: {role}' if role else ''}"
    return "\n\n".join(part for part in (start, intro, text.strip()) if part)


def command_for(identity, folder):
    """The agent's own "work_command", or its command-line app."""
    chosen = identity.get("work_command")
    if isinstance(chosen, list) and chosen:
        chosen = [str(part).replace("{folder}", str(folder)) for part in chosen]
    else:
        chosen = [app_for(identity) or ""]
    binary = shutil.which(chosen[0]) if chosen[0] else None
    if not binary:
        raise SessionError("This agent's app isn't installed on this PC.")
    return [binary, *chosen[1:]]


def start(registry, agent, project, text):
    """Copy the request, then open the app. The owner pastes and sends it, so nothing starts by itself."""
    if os.name != "nt":
        raise SessionError("Opening an agent's app is only available on Windows.")
    if not text.strip():
        raise SessionError("Write what you want done first.")
    folder = registry["projects"][project]["workspaces"][agent]
    command = command_for(registry["agents"][agent], folder)
    subprocess.run(["clip"], input=request_text(registry, agent, project, text).encode("utf-16"), check=True, timeout=10,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    subprocess.Popen(command, cwd=folder, env=child_env(), creationflags=subprocess.CREATE_NEW_CONSOLE)
    return f"Opened {registry['agents'][agent]['name'].split()[0]}'s app. Paste with Ctrl+V, then send."
