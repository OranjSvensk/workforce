"""Every test uses this made-up home folder, never a real one."""
import os
from pathlib import Path

os.environ["WORKFORCE_HOME"] = str(Path(__file__).with_name("home"))
