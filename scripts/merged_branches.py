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

"""Which branches are finished, and which of those have to stay anyway.

The graph marks merged branches with these rules, and the `clean-up` pipeline
applies them again before it deletes one.
"""

from typing import Any

from branch_topology import GitSource, non_empty_lines
from landed_work import is_landed

# `requirements` is where the requirements workflow of Artalized keeps
# committing, however often it is merged.
_LONG_LIVED = ("requirements",)


def is_merged(source: GitSource, branch: dict[str, Any], parent: str) -> bool:
    """Return whether *branch* was squashed into *parent*, here or elsewhere."""
    return branch.get("strategy") == "squash" and is_landed(source, branch["name"], parent)


def reasons_to_keep(source: GitSource, configuration: dict[str, Any]) -> dict[str, str]:
    """Return the branches that a clean-up leaves alone, each with the reason.

    A branch that is open somewhere may have work in progress that no commit
    shows, so it stays, also when that working tree looks clean.
    """
    reasons = {
        name: "long-lived" for name in configuration.get("longLived", _LONG_LIVED)
    }
    path = ""
    for line in non_empty_lines(source.run("worktree", "list", "--porcelain")):
        key, _, value = line.partition(" ")
        if key == "worktree":
            path = value
        elif key == "branch":
            reasons[value.removeprefix("refs/heads/")] = f"open in {path}"
    return reasons
