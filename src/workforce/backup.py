# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Copy an agent's unpublished work to another folder, ideally on another drive."""

import hashlib
import shutil
from pathlib import Path

from . import autonomy
from .audit import audit
from .presence import git, look, now, save_copy
from .session import SessionError, select_project

COMMANDS = ("backup",)
README = """Unpublished work by {agent} on {project}, saved {when}.

work.bundle holds the commits that weren't on {default} yet{unfinished}.
It needs a clone of {repository}. To bring everything back into one:

    git fetch "<this folder>/work.bundle" "refs/*:refs/backup/*"

{ignored}
"""


def register(commands):
    autonomy.common(commands.add_parser("backup", help="Copy an agent's unpublished work to the backup folder"))


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").digest()


def run(args):
    _, target = autonomy.registered(args.agent, args.project)
    registry = select_project(args.project)[1]
    root = registry.get("backup_folder")
    if not root:
        raise SessionError("Set backup_folder in workforce.json first, on another drive if you can.")
    workspace = Path(target["workspaces"][args.agent])
    if Path(root).resolve().is_relative_to(workspace.resolve()):
        raise SessionError("The backup folder can't be inside the agent's own folder.")
    branch, changed, new, default = look(workspace, target)
    if changed or new:
        save_copy(workspace, args.agent)
    refs = [f"refs/heads/{branch}"] if branch else []
    refs += git(workspace, "for-each-ref", "--format=%(refname)", f"refs/workforce/saved/{args.agent}/").splitlines()
    refs = [ref for ref in refs if git(workspace, "rev-list", "--count", f"{default}..{ref}") != "0"]
    extra = [workspace / name for name in target.get("backup_ignored", []) if name and not Path(name).is_absolute() and ".." not in Path(name).parts]
    extra = [folder for folder in extra if folder.is_dir()]
    if not refs and not extra:
        print("Nothing to back up. All of this agent's work is already on the default branch.")
        return 0
    folder = Path(root) / f"{args.agent}-{now():%Y-%m-%d-%H%M%S}"
    part = folder.with_name("." + folder.name + ".part")  # only a finished backup gets the real name
    part.mkdir(parents=True)
    if refs:
        git(workspace, "bundle", "create", str(part / "work.bundle"), *refs, f"^{default}")
        git(workspace, "bundle", "verify", str(part / "work.bundle"))
    copied = 0
    for source in extra:
        for file in source.rglob("*"):
            if file.is_file() and not file.is_symlink():
                copy = part / "ignored" / file.relative_to(workspace)
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(file, copy)
                if digest(file) != digest(copy):
                    raise SessionError(f"The copy of {file.name} doesn't match. The backup was not finished.")
                copied += 1
    (part / "README.txt").write_text(README.format(
        agent=args.agent, project=args.project, when=f"{now():%Y-%m-%d %H:%M} UTC", default=target["default_branch"],
        repository=target["repository"], unfinished=", and copies of unfinished files" if any("/saved/" in r for r in refs) else "",
        ignored="The ignored folder holds files Git doesn't track." if copied else "Files that Git ignores are not included."), encoding="utf-8")
    part.rename(folder)
    audit(args.agent, "agent.backup", target["repository"], "success")
    print(f"Backed up and checked: {folder}")
    return 0
