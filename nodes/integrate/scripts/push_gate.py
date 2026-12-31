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

"""Ask whether to push the target; approving the integration did not say so."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import integration
import pipeline_ops

_LISTED = 50


def _commits(revisions: str) -> str:
    return pipeline_ops.git("log", "--oneline", f"--max-count={_LISTED}", revisions).rstrip()


def _prompt(target: str, commit: str) -> str:
    """Name what the push publishes, and what it leaves behind."""
    lines = [f"Push '{target}' to origin, up to the approved commit {commit[:12]}?"]
    tracked = f"refs/remotes/origin/{target}"
    if pipeline_ops.git_status("rev-parse", "--verify", "--quiet", tracked).returncode == 0:
        count = pipeline_ops.git("rev-list", "--count", f"{tracked}..{commit}").strip()
        lines += ["", f"{count} commits will be pushed:", _commits(f"{tracked}..{commit}")]
    later = _commits(f"{commit}..refs/heads/{target}")
    if later:
        lines += ["", f"Not pushed, committed on '{target}' after the approval:", later]
    return "\n".join(lines)


def main() -> None:
    payload = pipeline_ops.read_payload()
    try:
        state = integration.load_state(payload)
        prompt = _prompt(state["target"], state["integration_head"])
        decision = integration.ask(prompt, ["push", "keep_local"])
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return
    integration.write_outputs(decision=decision)


if __name__ == "__main__":
    main()
