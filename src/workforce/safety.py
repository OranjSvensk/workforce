# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Refuse text that looks like it holds a secret before it can be posted."""

import re
from pathlib import Path

from .session import SessionError

SECRET = re.compile(
    r"gh[pousr]_[\w-]{12,}|github_pat_[\w-]{12,}|(?:AKIA|ASIA)[A-Z0-9]{16}|"
    r"-----BEGIN [^-]*PRIVATE KEY-----|sk-[\w-]{16,}|xox[baprs]-[\w-]{10,}|"
    r"bearer\s+\S{8,}|eyJ[\w-]{8,}\.[\w-]+\.[\w-]+|"
    r"(?:password|passwd|api[_ -]?key|secret|token|authorization)['\"]?\s*[:=]\s*\S+",
    re.I)


def clean(value):
    # Catches common key formats. It cannot recognise every secret.
    if SECRET.search(value or ""):
        raise SessionError("Possible secret blocked. Remove it before posting.")
    return value


def screen(args):
    """Check the title, labels and body of anything about to be previewed or posted."""
    for text in (getattr(args, "title", None), *(getattr(args, "label", None) or [])):
        clean(text)
    if getattr(args, "body_file", None):
        try:
            clean(Path(args.body_file).read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError) as error:
            raise SessionError("Could not read the --body-file as UTF-8 text.") from error
    clean(getattr(args, "body", None))
