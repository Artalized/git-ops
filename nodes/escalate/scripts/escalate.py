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

"""Raise the human-in-the-loop request and route the run on the answer.

The node speaks the engine's dialog-file protocol: it writes a request carrying
the prompt and the decision options into the dialog directory and blocks, which
is what turns the node run into the pending-human state and suspends the run.
The engine validates the answer against the advertised options before it ever
reaches this script, so the printed decision is always one of them.

No repository write has happened when the request goes out, so the branches stay
exactly as the run found them for as long as it is outstanding -- there is
nothing to roll back, silently or otherwise.

The node reaches here only through the gate's escalate channel, and a routing
channel carries no payload, so what the prompt says about the operation is
re-derived here rather than handed on, from the trigger's own inputs. Referencing the review directly would make this node one of the
review's consumers and start it the moment the review finished, ahead of the
gate that decides whether a human is needed at all.
"""

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import pipeline_ops

PROCEED = "proceed"
ABORT = "abort"

_POLL_SECONDS = 0.2


def _reason(approval: str) -> str:
    """Return why the run escalated, in the words the human is shown."""
    if approval == pipeline_ops.ASK_ALWAYS:
        return "Your settings ask for approval every time."
    return (
        "The review's confidence did not clear the pack's configured threshold, "
        "so the gate would not apply the operation unattended."
    )


def _decision(plan: dict[str, object]) -> str:
    """Return the closing paragraph naming both decision options."""
    return (
        f"The repository is unchanged. Choose '{PROCEED}' to apply the "
        f"{plan['operation']} anyway, or '{ABORT}' to end the run without writing."
    )


def _prompt(approval: str, plan: dict[str, object]) -> str:
    """Return the full prompt text the human decides on."""
    return "\n\n".join(
        [
            f"Supervised {plan['direction']}: {pipeline_ops.describe(plan)}.",
            _reason(approval),
            _decision(plan),
        ]
    )


def _await_response(dialog_directory: Path) -> str:
    """Block until the human answers, and return the answer."""
    response_file = dialog_directory / "response.json"
    while not response_file.is_file():
        time.sleep(_POLL_SECONDS)
    answer = json.loads(response_file.read_text()).get("response", "")
    response_file.unlink()
    return str(answer).strip()


def main() -> None:
    payload = pipeline_ops.read_payload()
    try:
        plan = pipeline_ops.plan_of(payload)
        approval = pipeline_ops.approval_mode(payload)
    except (pipeline_ops.PlanError, ValueError) as error:
        pipeline_ops.fail(f"escalate: {error}")
        return

    dialog_directory = os.environ.get("ARTALIZED_DIALOG_DIR", "")
    if not dialog_directory:
        pipeline_ops.fail(
            "escalate: no dialog channel was provided; the node must be declared "
            "interactive"
        )
        return

    directory = Path(dialog_directory)
    (directory / "request.json").write_text(
        json.dumps(
            {
                "prompt": _prompt(approval, plan),
                "type": "choice",
                "choices": [PROCEED, ABORT],
            }
        )
    )
    answer = _await_response(directory)
    print(f"escalate: the human answered '{answer}'")
    print(answer if answer in (PROCEED, ABORT) else ABORT)


if __name__ == "__main__":
    main()
