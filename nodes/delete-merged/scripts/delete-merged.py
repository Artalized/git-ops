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

"""Delete the named branches that are merged, and say how to bring each one back.

The caller chose the branches from a list that may be out of date, so every
branch is judged again right before it goes. Only local branches are deleted.
A branch that has to stay is reported and does not stop the others.
"""

import os
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import branch_topology
import merged_branches
import pipeline_ops


def _verdict(source: branch_topology.GitSource, name: str) -> tuple[str, str | None, str]:
    """Return the branch that *name* means, why it has to stay, and how its parent took it.

    The reason is None when the branch can go.
    """
    configuration = pipeline_ops.configuration()
    branch = branch_topology.resolve_branch_topology(source, configuration, name)
    if branch is None:
        return name, "it does not exist", ""
    name = branch["name"]
    kept = merged_branches.reasons_to_keep(source, configuration).get(name)
    if kept is not None:
        return name, f"it is {kept}", ""
    parent = branch["parentId"]
    if parent is None:
        return name, "it has no parent branch here", ""
    state = merged_branches.merge_state(source, branch, parent)
    reason = None
    taken = ""
    if state == merged_branches.NOT_MERGED:
        reason = f"{parent} does not have all of its work"
    elif state == merged_branches.NO_MERGE_COMMIT:
        reason = f"{parent} has no merge commit for it, so it is new or was fast-forwarded"
    elif state == merged_branches.MERGE_COMMIT:
        reason = _reason_of_dependents(source, configuration, name, parent)
        taken = f", whose commits {parent} has through a merge commit"
    return name, reason, taken


def _verdict_or_doubt(
    source: branch_topology.GitSource, name: str
) -> tuple[str, str | None, str]:
    """Return the verdict on *name*; a branch that git cannot judge has to stay."""
    try:
        verdict = _verdict(source, name)
    except branch_topology.GitError as error:
        verdict = name, f"git could not judge it: {error}", ""
    return verdict


def _reason_of_dependents(
    source: branch_topology.GitSource, configuration: dict, name: str, parent: str
) -> str | None:
    """Return why branches that depend on *name* keep it, or None when none does."""
    reason = None
    children = merged_branches.branches_built_on(source, configuration, name)
    if children:
        reason = f"it is the parent of {', '.join(children)}"
    else:
        builders = merged_branches.branches_with_work_on(source, configuration, name, parent)
        if builders:
            verb = "builds" if len(builders) == 1 else "build"
            reason = f"{', '.join(builders)} {verb} on it"
    return reason


def _delete(name: str) -> str | None:
    """Delete *name* and return the commit it was at, or None when git refuses."""
    reference = f"refs/heads/{name}"
    commit = pipeline_ops.git("rev-parse", "--short", reference).strip()
    # `-D`, because git does not recognise a squash. It still refuses a branch
    # that a rebase or bisect in some worktree is busy with.
    pipeline_ops.git_status("branch", "-D", "--", name)
    remains = pipeline_ops.git_status("show-ref", "--verify", "--quiet", reference)
    return None if remains.returncode == 0 else commit


def _report(outcome: str) -> None:
    """Print *outcome*, and show it on the run where the engine offers that."""
    print(outcome, flush=True)
    progress = os.environ.get("ARTALIZED_HEADLINE_FILE")
    if progress:
        with Path(progress).open("a", encoding="utf-8") as stream:
            stream.write(f"{outcome}\n")


def _clean_up(names: list[str]) -> list[str]:
    """Delete what may go of *names*, report each outcome, and return what stayed."""
    source = branch_topology.GitSource(pipeline_ops.workspace_root())
    kept = []
    for requested in names:
        name, reason, taken = _verdict_or_doubt(source, requested)
        commit = _delete(name) if reason is None else None
        if commit is not None:
            _report(
                f"Deleted {name}{taken}. To bring it back: git branch {shlex.quote(name)} {commit}"
            )
        else:
            kept.append(f"{name}: {reason or 'git refused to delete it'}")
            _report(f"Kept {kept[-1]}")
    return kept


def main() -> None:
    names = str(pipeline_ops.read_payload().get("branches", "")).split()
    if not names:
        pipeline_ops.fail("clean-up: no branches were named")
    try:
        with pipeline_ops.exclusive_write("delete merged branches"):
            kept = _clean_up(names)
    except (pipeline_ops.PlanError, branch_topology.GitError) as error:
        pipeline_ops.fail(f"clean-up: {error}")
    if len(kept) == len(names):
        pipeline_ops.fail(f"clean-up: nothing was deleted. {'; '.join(kept)}")


if __name__ == "__main__":
    main()
