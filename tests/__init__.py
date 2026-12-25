# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Every test uses this made-up home folder, never a real one."""
import os
from pathlib import Path

os.environ["WORKFORCE_HOME"] = str(Path(__file__).with_name("home"))
