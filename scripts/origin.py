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

"""Tell whether a step of this run can push to `origin`, and why not.

In Artalized's sandbox a step has no network and no login. The engine pushes for it, over SSH or to a
local path only. An `https` address needs the login of the user, so the user has to push there.
Prints the reason as one word (`no-remote`, `https`), or nothing when a push is possible.
"""

import subprocess
import sys

# In the sandbox the engine puts its own helper in the place of the origin.
_ENGINE_HELPER = "artalized::"
_NEEDS_A_LOGIN = ("https://", "http://", "git://")


def _git(*arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments], capture_output=True, text=True, check=False
    )
    return completed.stdout.strip() if completed.returncode == 0 else ""


def push_obstacle() -> str:
    """Return why this run cannot push to `origin`, or an empty string when it can."""
    configured = _git("config", "--get", "remote.origin.url")
    obstacle = ""
    if not configured:
        obstacle = "no-remote"
    elif configured.lower().startswith(_NEEDS_A_LOGIN) and _git(
        "remote", "get-url", "origin"
    ).startswith(_ENGINE_HELPER):
        obstacle = "https"
    return obstacle


if __name__ == "__main__":
    sys.stdout.write(push_obstacle())
