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

"""Publish the integrated ref, only ever behind the human turn.

A script node runs under a deny-by-default sandbox with no network grant, so the
pack does not assume an unattended remote write is available. Publishing is off
unless the operator both enables it in the pack's configuration and gives the
workspace the remote it names; when it is off the node says so and the
integration stays on local refs, which is a reported outcome rather than a
failure.

Publishing does not mutate the working tree, so it takes the workspace write
slot only to resolve the ref it publishes and releases it before the network
round trip.

**This node never fails the run.** It is the terminal node of a pipeline whose
write has already committed, so no outcome it can observe is an integration
failure -- a disabled publish, a missing remote, contention, an unreachable or
rejecting remote, and a workspace it cannot even read are all reported and the
run succeeds. Failing any of them would have the client roll its optimistic
state back over a write that did in fact happen. What each outcome reports is
distinguished, though: only an outcome that actually observed the integration
claims it stays on local refs.
"""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import pipeline_ops

# The sha is resolved under the write slot and published with the slot already
# released, so a second supervised run that lands in that interval leaves this
# one publishing a now-stale sha the remote refuses as non-fast-forward. One
# retry re-resolves and republishes; a rejection that is not that race is
# refused identically both times and is then reported.
_PUBLISH_ATTEMPTS = 2


def _resolve(target: str) -> str:
    """Return the sha to publish, read under the workspace's write slot."""
    with pipeline_ops.exclusive_write(f"read {target} to publish"):
        resolved = pipeline_ops.git_status("rev-parse", pipeline_ops.branch_reference(target))
    if resolved.returncode != 0:
        raise pipeline_ops.PlanError(resolved.stderr.strip())
    return resolved.stdout.strip()


def _publish(remote: str, target: str, sha: str) -> subprocess.CompletedProcess:
    """Publish *sha* as *target* on *remote*, explicitly rather than by ref name."""
    return pipeline_ops.git_status("push", remote, f"{sha}:refs/heads/{target}")


def _attempt(remote: str, target: str) -> str:
    """Return the one line describing what the publish attempt observed."""
    outcome = ""
    for _ in range(_PUBLISH_ATTEMPTS):
        try:
            published = _resolve(target)
        except pipeline_ops.WorkspaceBusy as error:
            return f"push: {error}; the integration stays on local refs"
        except pipeline_ops.PlanError as error:
            # The workspace could not be read at all, so this node has observed
            # nothing about the integration and must not claim it is on local
            # refs -- it only reports that the publish never happened.
            return f"push: the publish could not be attempted: {error}"
        completed = _publish(remote, target, published)
        if completed.returncode == 0:
            return f"push: {target} published to {remote} at {published[:7]}"
        outcome = (
            f"push: {remote} rejected {target} ({completed.stderr.strip()}); "
            "the integration stays on local refs"
        )
    return outcome


def _outcome() -> str:
    """Return the one line describing what this node observed."""
    plan = pipeline_ops.plan_of(pipeline_ops.read_payload())

    settings = pipeline_ops.configuration()
    remote = str(settings.get("remote", "origin")).strip()
    if not settings.get("publishEnabled", False):
        return "push: publishing is not enabled; the integration stays on local refs"

    known = pipeline_ops.git("remote").split()
    if remote not in known:
        return f"push: no remote named '{remote}'; the integration stays on local refs"

    return _attempt(remote, str(plan["target"]))


def main() -> None:
    # The never-fails contract is held structurally rather than one guarded read
    # at a time: any error this node can observe -- an unreadable payload, an
    # unreadable configuration, a workspace it cannot query -- is reported and
    # the run succeeds, so a read added here later cannot silently break it.
    # Nothing about the integration was observed in that case, so the outcome
    # must not claim it stays on local refs.
    try:
        outcome = _outcome()
    except Exception as error:  # noqa: BLE001 - the contract is total by design
        outcome = f"push: the publish could not be attempted: {error}"
    print(outcome)


if __name__ == "__main__":
    main()
