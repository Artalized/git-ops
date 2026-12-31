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

"""Run the repository's test suite for the resolved operation.

The command is the pack's configuration, not the caller's: a supervised write
runs the suite the workspace declares, so the caller cannot weaken the gate by
naming a cheaper command. A workspace that declares no suite reports so and
passes -- the governed path still runs the review and the gate.
"""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import pipeline_ops


def main() -> None:
    try:
        plan = pipeline_ops.load_plan(pipeline_ops.read_payload())
    except (pipeline_ops.PlanError, ValueError) as error:
        pipeline_ops.fail(f"run-tests: {error}")
        return

    command = str(pipeline_ops.configuration().get("testCommand", "")).strip()
    print(f"run-tests: {pipeline_ops.describe(plan)}")
    if not command:
        print("run-tests: no test suite is configured for this workspace")
        sys.exit(0)

    print(f"run-tests: {command}")
    completed = subprocess.run(
        command,
        shell=True,
        cwd=str(pipeline_ops.workspace_root()),
        capture_output=True,
        text=True,
        check=False,
    )
    print(completed.stdout, end="")
    print(completed.stderr, end="", file=sys.stderr)
    sys.exit(completed.returncode)


if __name__ == "__main__":
    main()
