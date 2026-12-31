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

"""Push the fast-forwarded target to origin."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import integration
import pipeline_ops


def main() -> None:
    payload = pipeline_ops.read_payload()
    try:
        state = integration.load_state(payload)
        target, commit = state["target"], state["integration_head"]
        if not integration.is_ancestor(commit, f"refs/heads/{target}"):
            raise pipeline_ops.PlanError(
                f"'{target}' no longer contains the approved commit {commit[:12]}; nothing pushed"
            )
        # The approved commit, not whatever the branch holds by now.
        pipeline_ops.git("push", "origin", f"{commit}:refs/heads/{target}")
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return
    print(f"pushed '{target}' to origin at {commit[:12]}")


if __name__ == "__main__":
    main()
