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

"""Ask the user to confirm test commands that no committed list names."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import integration
import integration_tests
import pipeline_ops


def main() -> None:
    payload = pipeline_ops.read_payload()
    prompt = (
        f"There is no {integration_tests.LIST_PATH}. These test commands were found in the "
        f"project's files:\n\n{payload.get('commands', '')}\n\n"
        "Run them to judge the integration?"
    )
    try:
        decision = integration.ask(prompt, ["run", "stop"])
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return
    integration.write_outputs(decision=decision)


if __name__ == "__main__":
    main()
