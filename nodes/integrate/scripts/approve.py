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

"""Ask the user to approve the report before the target changes."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import integration
import pipeline_ops


def main() -> None:
    payload = pipeline_ops.read_payload()
    try:
        state = integration.load_state(payload)
        decision = integration.ask(
            f"{state['report']}\n\nFast-forward '{state['target']}' to this result? "
            "Nothing is pushed by this answer.",
            ["approve", "reject"],
        )
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return
    if decision != "approve":
        print(
            f"Rejected: '{state['target']}' is unchanged. The integration result is left on "
            f"the branch '{state['integration_branch']}'."
        )
    integration.write_outputs(decision=decision)


if __name__ == "__main__":
    main()
