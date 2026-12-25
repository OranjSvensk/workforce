# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Open an agent's real app in its own folder, with the request ready to paste."""

import os
import re
import shutil
import subprocess
from urllib.parse import quote

from .chat import app_for, child_env
from .session import SessionError

LINK = re.compile(r"(?!https?:|file:)[a-z][a-z0-9+.-]*://\S+")  # an app's own link, such as claude://
LINK_TEXT = 6000  # Windows cuts off very long links, so longer requests are only copied


def request_text(registry, agent, project, text):
    identity, target = registry["agents"][agent], registry["projects"][project]
    intro = str(registry.get("work_intro") or "").strip()
    role = target.get("roles", {}).get(agent)
    start = f"You are {identity['name']}, working on {project}.{f' Your role: {role}' if role else ''}"
    return "\n\n".join(part for part in (start, intro, text.strip()) if part)


def link_for(template, folder, text):
    """Fill in an app link. Returns (link, whether the message is in it)."""
    if not LINK.fullmatch(template):
        raise SessionError("work_command must be a list, or an app link such as claude://.")
    fits = "{text}" in template and len(quote(text, safe="")) <= LINK_TEXT
    return template.replace("{folder}", quote(str(folder), safe="")).replace("{text}", quote(text, safe="") if fits else ""), fits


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
    folder, identity = registry["projects"][project]["workspaces"][agent], registry["agents"][agent]
    chosen, name = identity.get("work_command"), identity["name"].split()[0]
    link = chosen if isinstance(chosen, str) else None
    request = request_text(registry, agent, project, text)
    if link and "{folder}" not in link:
        request += f"\n\nWork only in this folder: {folder}"
    ready, filled = link_for(link, folder, request) if link else (command_for(identity, folder), False)
    # Always copied too, in case the app opens without the message.
    subprocess.run(["clip"], input=request.encode("utf-16"), check=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
    if link:
        os.startfile(ready)
    else:
        subprocess.Popen(ready, cwd=folder, env=child_env(), creationflags=subprocess.CREATE_NEW_CONSOLE)
    steps = "Your message should be filled in. If it isn't, press Ctrl+V." if filled else "Paste with Ctrl+V."
    where = f" Choose the project folder first: {folder}." if link and "{folder}" not in link else ""
    return f"Opened {name}'s app.{where} {steps} Check it, then send."
