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

"""Perform the resolved operation against the workspace repository's local refs.

This is the only node that writes to the repository, and it is only ever reached
after the gate has routed -- autonomously when the review cleared the threshold,
or through the human turn when it did not. Everything before it is read-only,
which is what leaves the branches unchanged while an escalation is outstanding.

A failure restores the checkout the run found: an aborted merge or rebase leaves
no half-applied state behind, a source branch the operation had already rewritten
is put back at its original tip, and the run fails rather than reporting a write
it did not complete. Untracked state is never touched, in either direction.

The write is held under the workspace's single write lock, because the working
tree it moves is shared by every run against the workspace and the engine's run
lane does not serialize them.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import pipeline_ops


def _checked_out_branch() -> str:
    """Return the branch the workspace has checked out."""
    return pipeline_ops.git("rev-parse", "--abbrev-ref", "HEAD").strip()


def _abandon_in_progress_operation(directory: Path) -> None:
    """Undo any merge or rebase this node left half-applied in *directory*.

    A squash merge records no MERGE_HEAD, so `merge --abort` does not know about
    it and the conflicted index survives; the reset is what clears that case.

    Only tracked state is unwound, which is the only state the node is allowed to
    touch: `require_writable` deliberately admits untracked files, so a
    worktree-wide `git clean` here would erase exactly what that check was told
    to ignore -- an operator's untracked work, and the engine's own `.artalized/`
    directory, which carries the running pipeline's execution context.
    """
    pipeline_ops.git_status("merge", "--abort", directory=directory)
    pipeline_ops.git_status("rebase", "--abort", directory=directory)
    pipeline_ops.git_status("reset", "--hard", "HEAD", directory=directory)


def _enter(branch: str) -> Path:
    """Return a working tree that has *branch* checked out."""
    directory = pipeline_ops.directory_of(branch)
    if directory == pipeline_ops.workspace_root():
        pipeline_ops.git("checkout", branch)
    return directory


def _apply(plan: dict[str, object]) -> None:
    """Run the git commands *plan* resolves to."""
    operation = plan["operation"]
    source = str(plan["source"])
    target = str(plan["target"])

    if operation == pipeline_ops.MERGE:
        pipeline_ops.git("merge", "--no-ff", "--no-edit", source, directory=_enter(target))
        return
    if operation == pipeline_ops.SQUASH:
        directory = _enter(target)
        pipeline_ops.git("merge", "--squash", source, directory=directory)
        pipeline_ops.git(
            "commit", "--message", f"Integrate {source} (squashed)", directory=directory
        )
        return
    if plan["direction"] == pipeline_ops.UPDATE:
        pipeline_ops.git("rebase", source, directory=_enter(target))
        return
    pipeline_ops.git("rebase", target, directory=_enter(source))
    pipeline_ops.git("merge", "--ff-only", source, directory=_enter(target))


def _rewritten_source(plan: dict[str, object]) -> str:
    """Return the branch *plan* rewrites before it lands, or an empty name.

    Only the rebase integrate rewrites a branch other than the one it lands on:
    it rebases the source onto the target and then fast-forwards the target onto
    it, so the source carries rewritten commits before the operation has
    committed to anything. If the fast-forward is then refused -- the target
    moved underneath the run -- the source must be put back, or the run would
    report no write while having durably rewritten the branch the caller asked
    to integrate.
    """
    rewrites_source = (
        plan["direction"] == pipeline_ops.INTEGRATE
        and plan["operation"] == pipeline_ops.REBASE
    )
    return str(plan["source"]) if rewrites_source else ""


def _read(*arguments: str, directory: Path | None = None) -> str:
    """Return one git command's output, or an empty string when it did not succeed.

    The recovery reads the repository to verify what it put back, and it runs
    while a failure is already being handled, so a read that cannot answer must
    report 'unknown' rather than raise over the failure it is describing.
    """
    completed = pipeline_ops.git_status(*arguments, directory=directory)
    return completed.stdout.strip() if completed.returncode == 0 else ""


def _restore(
    directories: list[Path], restore_to: str, rewritten: str, source_tip: str
) -> str:
    """Put the checkout, and any rewritten source branch, back where they were.

    Only *directories*, the working trees the operation wrote in, are touched: any
    other may hold uncommitted work that nobody checked for.

    Returns what the recovery could not put back, as one human sentence, or an
    empty string when the repository is as the run found it. The recovery's own
    commands can fail -- a rejected `update-ref` leaves the caller's branch
    durably rewritten -- and a run that reported only the original failure would
    state the write did not land while the repository is not as it was found. So
    the promised end state is verified rather than assumed.

    Every step the recovery owns is attempted, and what could not be put back is
    reported as the union of the conditions rather than the first one seen. The
    two steps are independent: a checkout the workspace refuses says nothing
    about whether the rewritten branch can be put back, and short-circuiting on
    it would both skip a restore that would have succeeded and drop the branch
    and sha an operator needs to repair it by hand.
    """
    workspace = pipeline_ops.workspace_root()
    for directory in directories:
        _abandon_in_progress_operation(directory)
    unrestored: list[str] = []

    if workspace in directories:
        pipeline_ops.git_status("checkout", restore_to)
        parked_on = _read("rev-parse", "--abbrev-ref", "HEAD")
        if parked_on != restore_to:
            unrestored.append(
                f"the workspace is left on '{parked_on or 'an unreadable HEAD'}', "
                f"expected '{restore_to}'"
            )

    if rewritten:
        # `reset --hard` is what moves a branch that is checked out; for any
        # other branch -- including the one the failed checkout left unentered
        # -- the ref is moved directly.
        directory = pipeline_ops.directory_of(rewritten)
        if _read("rev-parse", "--abbrev-ref", "HEAD", directory=directory) == rewritten:
            pipeline_ops.git_status("reset", "--hard", source_tip, directory=directory)
        else:
            pipeline_ops.git_status("update-ref", f"refs/heads/{rewritten}", source_tip)
        landed = _read("rev-parse", f"refs/heads/{rewritten}")
        if landed != source_tip:
            unrestored.append(
                f"branch '{rewritten}' is left rewritten at {landed or 'an unreadable ref'}, "
                f"expected {source_tip}; it needs manual repair"
            )

    return "; ".join(unrestored)


def _write(plan: dict[str, object]) -> None:
    """Apply *plan*, leaving the repository as it was found if it cannot land."""
    pipeline_ops.require_writable(plan)
    directories = [
        pipeline_ops.directory_of(branch) for branch in pipeline_ops.written_branches(plan)
    ]
    restore_to = _checked_out_branch()
    rewritten = _rewritten_source(plan)
    source_tip = pipeline_ops.git("rev-parse", rewritten).strip() if rewritten else ""

    try:
        _apply(plan)
    except pipeline_ops.PlanError as error:
        unrestored = _restore(directories, restore_to, rewritten, source_tip)
        if unrestored:
            raise pipeline_ops.PlanError(
                f"the integration failed AND the repository could not be restored: "
                f"{unrestored}. The integration failed with: {error}"
            ) from error
        raise

    landed = pipeline_ops.git("rev-parse", "--short", str(plan["target"])).strip()
    if pipeline_ops.workspace_root() in directories:
        pipeline_ops.git_status("checkout", restore_to)
    print(f"integrate: {plan['target']} is now at {landed}")


def main() -> None:
    try:
        plan = pipeline_ops.plan_of(pipeline_ops.read_payload())
    except (pipeline_ops.PlanError, ValueError) as error:
        pipeline_ops.fail(f"integrate: {error}")
        return

    print(f"integrate: {pipeline_ops.describe(plan)}")
    try:
        # The lock is taken around the whole write, and outside the recovery the
        # write itself performs: a run that cannot take it must not run `merge
        # --abort` or `reset --hard` over the holder's in-progress work.
        with pipeline_ops.exclusive_write(pipeline_ops.describe(plan)):
            _write(plan)
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return


if __name__ == "__main__":
    main()
