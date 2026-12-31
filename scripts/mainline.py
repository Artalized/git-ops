# Copyright 2026 Dennis Logghe
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Print the mainline branch of the repository in the current directory.

That is `mainline_branch` in .artalized/config.json where it is set, and otherwise the
branch that the repository itself treats as its main one.
"""

import json
import sys
from pathlib import Path

import branch_topology


def configured_mainline(workspace_root: Path) -> str:
    """Return the mainline that the workspace names, or an empty string."""
    try:
        settings = json.loads((workspace_root / ".artalized" / "config.json").read_text())
    except (OSError, ValueError):
        settings = {}
    value = settings.get("mainline_branch") if isinstance(settings, dict) else None
    return value.strip() if isinstance(value, str) else ""


if __name__ == "__main__":
    workspace = Path.cwd()
    sys.stdout.write(
        (configured_mainline(workspace) or branch_topology.detect_mainline(workspace)) + "\n"
    )
