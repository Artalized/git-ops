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

"""Run every test entry on the final result and write the report."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import integration
import integration_report
import integration_tests
import pipeline_ops


def main() -> None:
    payload = pipeline_ops.read_payload()
    try:
        state = integration.load_state(payload)
        branch = state["integration_branch"]
        # A fresh worktree: nothing that an earlier run built or left may help this one.
        integration.remove_worktree(Path(state["worktree"]))
        head = state["head"]
        worktree = integration.add_detached_worktree(state["key"], head)
        with integration.removing_worktree_on_failure(worktree):
            results = integration_tests.run_all(state["tests"], worktree)
        integration.remove_worktree(worktree)
        blocked = any(result["status"] != integration_tests.PASSED for result in results)
        offer = not blocked and head != state["target_sha"]
        state["final"] = results
        state["integration_head"] = head
        state["report"] = integration_report.render(state)
        nothing_merged = head == state["target_sha"] and not blocked
        if nothing_merged:
            integration.delete_branch(branch, head)
        integration.save_state(state)
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return
    print(state["report"])
    integration.write_outputs(
        offer=offer,
        blocked=blocked,
        report=state["report"],
        target=state["target"],
        integration_branch="" if nothing_merged else branch,
    )


if __name__ == "__main__":
    main()
