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

"""Resolve the operation the run will perform, and dry-run it.

Nothing here writes to the repository. The node emits the resolved plan for the
tests to act on. It fails on what can be seen beforehand to stop the write -- a
conflict between the two branches, uncommitted changes, a git operation that is
open where the write happens, a file that git does not track in the place of one
that the write brings, a worktree out of reach -- so that no review runs and
nobody is asked for an approval that cannot help. The engine reads a script
node's typed outputs from the file it names, not from stdout.
"""

import json
import os
import sys
from pathlib import Path

# The node scripts are deployed beside the pack's shared modules under the same
# pack root, and are spawned as bare files rather than as an installed package.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import pipeline_ops


def main() -> None:
    payload = pipeline_ops.read_payload()
    try:
        plan = pipeline_ops.resolve_plan(
            str(payload.get("branch_id", "")).strip(),
            str(payload.get("direction", "")).strip(),
        )
        pipeline_ops.require_no_conflict(plan)
        pipeline_ops.require_writable(plan)
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"precheck: {error}")
        return
    print(f"precheck: {pipeline_ops.describe(plan)}")
    outputs = {"plan": json.dumps(plan)}
    Path(os.environ["ARTALIZED_OUTPUT_FILE"]).write_text(json.dumps(outputs))


if __name__ == "__main__":
    main()
