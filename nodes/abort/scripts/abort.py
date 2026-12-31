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

"""End the run as failed, carrying the reason that routed the run here.

The non-zero exit is the point: an aborted or test-failed supervised write must
reach the caller as a failed run, because a client's optimistic prediction is
rolled back on the failure and would otherwise stay applied over a repository
that never changed.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import pipeline_ops


def main() -> None:
    payload = pipeline_ops.read_payload()
    reason = str(payload.get("reason") or "").strip()
    pipeline_ops.fail(f"aborted: {reason or 'the run was routed to its abort node'}")


if __name__ == "__main__":
    main()
