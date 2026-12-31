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

"""Create the integration worktree and run every test entry on the unchanged target."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import integration
import integration_tests
import pipeline_ops


def main() -> None:
    payload = pipeline_ops.read_payload()
    try:
        state = integration.load_state(payload)
        commits = [state["target_sha"]] + [
            state["branches"][name]["sha"] for name in state["order"]
        ]
        state["integration_branch"] = integration.integration_branch_name(state["target"], commits)
        worktree = integration.worktree_path(state["key"])
        integration.remove_worktree(worktree)
        integration.add_worktree(state["key"], state["integration_branch"], state["target_sha"])
        state["worktree"] = str(worktree)
        state["head"] = state["target_sha"]
        try:
            with integration.removing_worktree_on_failure(worktree):
                results = integration_tests.run_all(state["tests"], worktree)
                integration.restore(worktree)
        except integration_tests.CommandNotFound:
            # Nothing was merged yet, so nothing is worth keeping.
            integration.delete_branch(state["integration_branch"], state["target_sha"])
            raise
        state["baseline"] = results
        state["counted"] = [
            result["name"] for result in results if result["status"] == integration_tests.PASSED
        ]
        integration.save_state(state)
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return
    print(f"on the unchanged target: {integration_tests.statuses(results)}")
    integration.write_outputs(order="\n".join(state["order"]))


if __name__ == "__main__":
    main()
