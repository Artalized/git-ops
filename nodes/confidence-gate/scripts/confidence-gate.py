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

"""Route the run on the reviewed confidence and on when the caller wants to be asked.

The decision is the last line the node prints, which is the line the engine
matches against the node's routing map. The lines before it are the reasoning,
and they are what a reader of the run sees when asking why a run escalated.

Whether the write is possible is checked again, because the branches may have
moved during the tests and the review. The check writes nothing.

An unreadable confidence escalates, unless the caller asked for no approval. A
gate that cannot read the score has not evaluated anything.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import pipeline_ops

AUTONOMOUS = "autonomous"
ESCALATE = "escalate"

_DEFAULT_THRESHOLD = 0.8


def _confidence_of(raw: object) -> float | None:
    """Return the reviewed confidence as a number, or None when unreadable."""
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return None


def main() -> None:
    payload = pipeline_ops.read_payload()
    try:
        plan = pipeline_ops.plan_of(payload)
        approval = pipeline_ops.approval_mode(payload)
        pipeline_ops.require_no_conflict(plan)
        pipeline_ops.require_writable(plan)
    except (pipeline_ops.PlanError, ValueError) as error:
        pipeline_ops.fail(f"confidence-gate: {error}")
        return

    threshold = float(
        pipeline_ops.configuration().get("confidenceThreshold", _DEFAULT_THRESHOLD)
    )
    confidence = _confidence_of(pipeline_ops.review_of(payload)["confidence"])

    print(f"confidence-gate: {pipeline_ops.describe(plan)}")
    print(f"confidence-gate: threshold {threshold}")
    if approval == pipeline_ops.ASK_ALWAYS:
        print("confidence-gate: the settings ask for approval every time")
        print(ESCALATE)
        return
    if approval == pipeline_ops.ASK_NEVER:
        print(f"confidence-gate: reviewed confidence {confidence}")
        print("confidence-gate: the settings ask for no approval")
        print(AUTONOMOUS)
        return
    if confidence is None:
        print("confidence-gate: the review reported no readable confidence")
        print(ESCALATE)
        return
    print(f"confidence-gate: reviewed confidence {confidence}")
    if confidence < threshold:
        print("confidence-gate: confidence is below the configured threshold")
        print(ESCALATE)
        return
    print("confidence-gate: confidence clears the configured threshold")
    print(AUTONOMOUS)


if __name__ == "__main__":
    main()
