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

"""Fix the test commands of this run, from the target's commit."""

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
        entries = integration_tests.committed_list(state["target_sha"])
        detected = entries is None
        if detected:
            entries = integration_tests.detected_list(state["target_sha"])
        if not entries:
            raise pipeline_ops.PlanError(
                f"no test command was found. Add {integration_tests.LIST_PATH} to "
                f"'{state['target']}' and commit it, for example "
                '{"tests": [{"name": "unit", "command": "make test"}]}'
            )
        state["tests"] = entries
        integration.save_state(state)
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return
    commands = "\n".join(f"- {entry['command']} (from {entry['name']})" for entry in entries)
    source = (
        "Found in the project's files" if detected else f"Read from {integration_tests.LIST_PATH}"
    )
    print(f"{source}:\n{commands}")
    integration.write_outputs(needs_confirmation=detected, commands=commands)


if __name__ == "__main__":
    main()
