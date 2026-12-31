#!/usr/bin/env python3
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

"""Merge one branch into the integration worktree and test the result.

The merge stays only when it is clean and its tests pass. Otherwise the branch is
set aside, or, with ``resolve: agent``, left for the agent to repair.
"""

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import integration
import integration_merge
import integration_protected
import pipeline_ops

_NOT_RESOLVABLE = "; an agent may not resolve that"


def _beyond_the_agent(
    state: dict[str, Any], head: str, sha: str, worktree: Path, conflicts: list[str]
) -> str:
    """Return why the conflicts cannot go to the agent, or nothing."""
    why = ""
    unmarked = integration_merge.lacks_markers(worktree, conflicts)
    commands = integration_protected.command_files([head, sha], state["tests"])
    defining = sorted(set(conflicts) & commands)
    if unmarked:
        why += (
            f". {', '.join(unmarked)} carries no conflict markers (binary, or changed on one "
            "side and deleted or renamed on the other)"
        )
    if defining:
        why += f". {', '.join(defining)} defines what the tests run"
    return why + _NOT_RESOLVABLE if why else ""


def _merge(state: dict[str, Any], name: str, worktree: Path) -> bool:
    """Merge *name*; return whether the agent has to repair the result."""
    sha = state["branches"][name]["sha"]
    head = pipeline_ops.git("rev-parse", "HEAD", directory=worktree).strip()
    merge = pipeline_ops.git_status(
        "-c",
        "rerere.enabled=false",
        "merge",
        "--no-ff",
        "--no-commit",
        "--no-verify",
        sha,
        directory=worktree,
    )
    conflicts = integration_merge.unmerged(worktree)
    if merge.returncode != 0 and not conflicts:
        integration.reset(worktree, head)
        integration_merge.set_aside(state, name, f"git could not merge it: {merge.stderr.strip()}")
        return False
    if conflicts:
        reason = f"it conflicts in {', '.join(conflicts)}"
        if state["resolve"] != integration.OFF:
            reason += _beyond_the_agent(state, head, sha, worktree, conflicts)
        if state["resolve"] == integration.OFF or reason.endswith(_NOT_RESOLVABLE):
            integration.reset(worktree, head)
            integration_merge.set_aside(state, name, reason)
            return False
        tree = integration.snapshot_tree(worktree, state["key"])
        integration_merge.hand_to_agent(state, name, head, head, tree, conflicts, reason, "")
        return True

    integration_merge.commit_merge(state, name, worktree)
    # The branch's own files too: a merge can leave them as they were.
    changed = integration.changed_files(head, "HEAD", directory=worktree)
    files = sorted(set(changed) | set(state["branches"][name]["files"]))
    results, failing = integration_merge.test(state, files, worktree)
    if not failing:
        integration_merge.accept(state, name, integration.MERGED, results)
        return False
    reason = f"the merge breaks {', '.join(result['name'] for result in failing)}"
    output = integration_merge.failure_text(failing)
    if state["resolve"] == integration.OFF:
        integration.reset(worktree, head)
        integration_merge.set_aside(state, name, reason, results, output=output)
        return False
    merged = pipeline_ops.git("rev-parse", "HEAD", directory=worktree).strip()
    integration_merge.hand_to_agent(state, name, head, merged, merged, [], reason, output)
    state["pending"]["results"] = results
    return True


def main() -> None:
    payload = pipeline_ops.read_payload()
    name = str(payload.get("branch", "")).strip()
    needs_agent = False
    try:
        state = integration.load_state(payload)
        worktree = Path(state["worktree"])
        branch = state["branches"][name]
        opened = integration.ensure_worktree(state)
        with integration.removing_worktree_on_failure(worktree, state["head"]):
            at = pipeline_ops.git("rev-parse", "HEAD", directory=worktree).strip()
            # A merge that no outcome vouches for is a leftover of a broken attempt.
            if opened or at != state["head"]:
                integration.reset(worktree, state["head"])
            state.pop("pending", None)
            blocked = [
                other
                for other in branch["contains"]
                if state["records"].get(other, {}).get("outcome") == integration.SET_ASIDE
            ]
            if branch["unrelated"]:
                integration_merge.set_aside(
                    state, name, f"it shares no history with {state['target']}"
                )
            elif blocked:
                integration_merge.set_aside(
                    state, name, f"it contains {', '.join(blocked)}, which was set aside"
                )
            elif integration.is_ancestor(branch["sha"], "HEAD", directory=worktree):
                integration_merge.accept(state, name, integration.MERGED, [], "already contained")
            else:
                needs_agent = _merge(state, name, worktree)
        integration.save_state(state)
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return
    record = state["records"].get(name)
    print(f"{name}: {record['outcome'] if record else 'handed to the agent'}")
    integration.write_outputs(
        needs_agent=needs_agent,
        briefing=state["pending"]["briefing"] if needs_agent else "",
        worktree=state["worktree"],
    )


if __name__ == "__main__":
    main()
