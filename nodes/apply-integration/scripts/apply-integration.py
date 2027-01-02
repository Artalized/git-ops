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

The write starts only in working trees where no git operation is open and no
tracked file is changed, which is checked under the write lock.

A failure restores the checkout the run found. The run undoes only the merge or
the rebase that it started itself, a source branch the operation had already
rewritten is put back at its original tip, and the run fails rather than
reporting a write it did not complete.

An edit that reached a tracked file while the run was writing stays. When taking
the merge or the rebase back would discard it -- git refuses, or more is staged
than the run put there -- the operation is left open, the checkout is not
switched, and the failure says how to end it. Untracked files are never removed.

After a write that is done, the workspace goes back to where the run found it.
When an operation was started there meanwhile, or git refuses the switch, the
run still succeeds, leaves the checkout on the branch it wrote, and says so with
the command that goes back.

The write is held under the workspace's single write lock, because the working
tree it moves is shared by every run against the workspace and the engine's run
lane does not serialize them.
"""

import contextlib
import os
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import pipeline_ops


@dataclass
class StartedOperation:
    """A merge or a rebase that this run started, and where."""

    kind: str
    directory: Path
    branch: str
    # The tree that a merge or a squash is expected to stage, empty when unknown.
    staged_tree: str = ""
    # The tip of a source branch once its rebase has finished, which leaves
    # nothing open to take back.
    rebased_tip: str = ""


def _position(directory: Path | None = None) -> str:
    """Return where a working tree's HEAD is: its branch, or its commit when detached.

    An empty string means that it could not be read. The full ref name is read,
    because the short one of a branch that shares its name with a tag is
    `heads/<name>`, and checking that out detaches HEAD.
    """
    reference = pipeline_ops.git_status("symbolic-ref", "--quiet", "HEAD", directory=directory)
    if reference.returncode == 0:
        return reference.stdout.strip().removeprefix("refs/heads/")
    return _read("rev-parse", "HEAD", directory=directory)


def _left_in_place(operation: StartedOperation, reason: str, command: str) -> str:
    """Say that the run's own merge or rebase is still open, and how to end it."""
    name = "rebase" if operation.kind == pipeline_ops.REBASE else "merge"
    directory = shlex.quote(str(operation.directory))
    return (
        f"the run's unfinished {name} is still there in {operation.directory} "
        f"(branch '{operation.branch}') because {reason}. Keep what you need from that "
        f"directory, then run 'git -C {directory} {command}' to end it"
    )


def _one_line(said: str) -> str:
    return " ".join(said.split())


def _refusal(completed) -> str:
    """Say why git refused to take an operation back, on one line."""
    return (
        "git would not take it back, for example because a file in it was changed meanwhile "
        f"({_one_line(completed.stderr)})"
    )


def _merged_tree(source: str, directory: Path) -> str:
    """Return the tree that merging *source* into *directory*'s HEAD stages.

    An empty string means that there is none to compare with: the merge stops on
    a conflict, or this git cannot compute it.
    """
    completed = pipeline_ops.git_status(
        "merge-tree",
        "--write-tree",
        "HEAD",
        pipeline_ops.branch_reference(source),
        directory=directory,
    )
    return completed.stdout.split()[0] if completed.returncode == 0 else ""


def _undo_merge(operation: StartedOperation, *command: str) -> str:
    """Take back a merge with *command*, and return what is left when it stays.

    Both commands discard what is staged, so a merge whose index no longer holds
    what the run put there is left as it is.
    """
    if operation.staged_tree:
        staged_now = pipeline_ops.git_status("write-tree", directory=operation.directory)
        if staged_now.returncode != 0:
            return _left_in_place(operation, _refusal(staged_now), "reset --hard")
        if staged_now.stdout.strip() != operation.staged_tree:
            reason = "what is staged there is no longer what the run put there"
            return _left_in_place(operation, reason, "reset --hard")
    completed = pipeline_ops.git_status(*command, directory=operation.directory)
    if completed.returncode == 0:
        return ""
    return _left_in_place(operation, _refusal(completed), "reset --hard")


def _holds_more_than_the_rebase_staged(directory: Path) -> bool:
    """Return whether something is staged in *directory* that the rebase did not put there.

    A rebase that stopped at a commit stages that commit's merge, which
    `merge-tree` computes again, apart from the files in conflict. With no such
    commit, whatever is staged is not the run's. A git that cannot compute the
    tree cannot tell, and the answer is then no.
    """
    if not _read("diff", "--cached", "--name-only", "HEAD", directory=directory):
        return False
    commit = _read("rev-parse", "--verify", "--quiet", "REBASE_HEAD", directory=directory)
    if not commit:
        return True
    merged = pipeline_ops.git_status(
        "merge-tree",
        "--write-tree",
        f"--merge-base={commit}^",
        "HEAD",
        commit,
        directory=directory,
    )
    if merged.returncode not in (0, 1):
        return False
    expected = merged.stdout.split()[0]
    return bool(
        _read("diff", "--cached", "--name-only", "--diff-filter=u", expected, directory=directory)
    )


def _undo_rebase(operation: StartedOperation) -> str:
    """Take back a rebase without the hard reset of `rebase --abort`.

    `reset --merge` drops what the rebase had staged and keeps every other
    change, `rebase --quit` forgets the rebase, and the checkout returns to the
    branch, which the rebase had not moved yet. A later step runs only when the
    one before it worked.

    `reset --merge` also drops what someone else staged, so a rebase under which
    something like that is found is left as it is.

    Returns an empty string, or a sentence about what is still there.
    """
    if _holds_more_than_the_rebase_staged(operation.directory):
        reason = "what is staged there is not only what the rebase put there"
        return _left_in_place(operation, reason, "rebase --abort")
    for command in (("reset", "--merge", "HEAD"), ("rebase", "--quit")):
        completed = pipeline_ops.git_status(*command, directory=operation.directory)
        if completed.returncode != 0:
            return _left_in_place(operation, _refusal(completed), "rebase --abort")
    switched = pipeline_ops.git_status("checkout", operation.branch, directory=operation.directory)
    if switched.returncode == 0:
        return ""
    directory = shlex.quote(str(operation.directory))
    return (
        f"the run's rebase in {operation.directory} was ended, but it could not be switched "
        f"back to '{operation.branch}' ({_one_line(switched.stderr)}). It is left on a detached "
        "HEAD. Move aside what you want to keep, then run "
        f"'git -C {directory} checkout -f {shlex.quote(operation.branch)}'"
    )


def _undo_started_operation(operation: StartedOperation) -> str:
    """Take back the one merge or rebase that this run started.

    The write starts only where no operation is open, so one that is open now,
    of the kind the run started there, is the run's own. Each command takes back
    exactly that operation and runs only when it did start: `merge --abort` and
    `reset --merge` both refuse when a file of the merge has a change that is not
    staged. A rebase is taken back by `_undo_rebase`. A squash merge records no
    MERGE_HEAD, so it is known by the SQUASH_MSG it leaves, and `reset --merge`
    is what takes its staged result back.

    Nothing here removes an untracked file: `require_writable` deliberately
    admits them, so a worktree-wide `git clean` would erase an operator's
    untracked work and the engine's own `.artalized/` directory, which carries
    the running pipeline's execution context.

    Returns an empty string, or a sentence about what is still there.
    """
    if operation.rebased_tip:
        return ""
    in_progress = pipeline_ops.operation_in_progress(operation.directory)
    squash_message = pipeline_ops.git_directory_of(operation.directory) / "SQUASH_MSG"
    problem = ""
    if operation.kind == pipeline_ops.MERGE and in_progress == "merge":
        problem = _undo_merge(operation, "merge", "--abort")
    elif operation.kind == pipeline_ops.REBASE and in_progress == "rebase":
        problem = _undo_rebase(operation)
    elif operation.kind == pipeline_ops.SQUASH and squash_message.exists():
        problem = _undo_merge(operation, "reset", "--merge", "HEAD")
    return problem


def _enter(branch: str) -> Path:
    """Return a working tree that has *branch* checked out, with no operation open in it.

    One that is open now was started after the write began. Stopping here keeps
    the run from taking it for its own.
    """
    directory = pipeline_ops.directory_of(branch)
    if directory == pipeline_ops.workspace_root():
        pipeline_ops.git("checkout", branch)
    operation = pipeline_ops.operation_in_progress(directory)
    if operation:
        raise pipeline_ops.PlanError(
            f"a {operation} was started in {directory} while the run was writing, so the run "
            "stopped there. Finish or abort it, then run again"
        )
    return directory


def _named_for_git(branch: str, directory: Path) -> str:
    """Return the name to give a git command that merges or rebases onto *branch*.

    Git puts the name it is given into the message of a merge commit and into
    its own messages, so the short name is kept where git reads it as the branch.
    Where something else has that name too, a tag for example, git reads it as
    that or calls it ambiguous, and the full name is given.
    """
    reference = pipeline_ops.branch_reference(branch)
    named = _read("rev-parse", "--symbolic-full-name", branch, directory=directory)
    return branch if named == reference else reference


def _apply(plan: dict[str, object], started: list[StartedOperation]) -> None:
    """Run the git commands *plan* resolves to.

    Each merge or rebase is added to *started*, with the working tree it runs
    in and its branch, directly before it runs, so that a failure takes back
    those and nothing else.
    """
    operation = str(plan["operation"])
    source = str(plan["source"])
    target = str(plan["target"])

    if operation == pipeline_ops.MERGE:
        directory = _enter(target)
        staged_tree = _merged_tree(source, directory)
        started.append(StartedOperation(pipeline_ops.MERGE, directory, target, staged_tree))
        pipeline_ops.git(
            "merge", "--no-ff", "--no-edit", _named_for_git(source, directory), directory=directory
        )
        return
    if operation == pipeline_ops.SQUASH:
        directory = _enter(target)
        squash = StartedOperation(pipeline_ops.SQUASH, directory, target)
        started.append(squash)
        pipeline_ops.git(
            "merge", "--squash", _named_for_git(source, directory), directory=directory
        )
        squash.staged_tree = _read("write-tree", directory=directory)
        pipeline_ops.git(
            "commit", "--message", f"Integrate {source} (squashed)", directory=directory
        )
        return
    if plan["direction"] == pipeline_ops.UPDATE:
        directory = _enter(target)
        started.append(StartedOperation(pipeline_ops.REBASE, directory, target))
        pipeline_ops.git("rebase", _named_for_git(source, directory), directory=directory)
        return
    directory = _enter(source)
    rebase = StartedOperation(pipeline_ops.REBASE, directory, source)
    started.append(rebase)
    pipeline_ops.git("rebase", _named_for_git(target, directory), directory=directory)
    rebase.rebased_tip = _read("rev-parse", f"refs/heads/{source}", directory=directory)
    landing = _enter(target)
    pipeline_ops.git("merge", "--ff-only", _named_for_git(source, landing), directory=landing)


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


def _put_back_source(branch: str, source_tip: str, rebased_tip: str) -> str:
    """Move *branch* back to *source_tip*, only while it is still where the rebase left it.

    A branch that has moved since holds commits that moving it back would drop.

    Returns an empty string, or a sentence about where the branch is left.
    """
    reference = f"refs/heads/{branch}"
    current = _read("rev-parse", reference)
    if rebased_tip and current == rebased_tip:
        # `reset --keep` is what moves a branch that is checked out: it takes
        # the files back with the branch, keeps a change that is not committed,
        # and refuses when it cannot keep one. For any other branch -- including
        # the one the failed checkout left unentered -- the ref is moved directly.
        directory = pipeline_ops.directory_of(branch)
        if _position(directory) == branch:
            pipeline_ops.git_status("reset", "--keep", source_tip, directory=directory)
        else:
            pipeline_ops.git_status("update-ref", reference, source_tip, rebased_tip)
    landed = _read("rev-parse", reference)
    if landed == source_tip:
        return ""
    if rebased_tip and landed and landed != rebased_tip:
        return (
            f"branch '{branch}' got new commits after the run rebased it, so it is left at "
            f"{landed}; before the run it was at {source_tip}"
        )
    return (
        f"branch '{branch}' is left rewritten at {landed or 'an unreadable ref'}, "
        f"expected {source_tip}; it needs manual repair"
    )


def _restore(
    started: list[StartedOperation],
    directories: list[Path],
    restore_to: str,
    rewritten: str,
    source_tip: str,
) -> str:
    """Put the checkout, and any rewritten source branch, back where they were.

    Only *directories*, the working trees the operation wrote in, are touched: any
    other may hold uncommitted work that nobody checked for. In those, only the
    operations in *started* are taken back, last one first.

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
    problems = [_undo_started_operation(operation) for operation in reversed(started)]
    unrestored = [problem for problem in problems if problem]

    if workspace in directories:
        # Switching away from an operation that is still open, the run's own or
        # someone else's, would carry its files to the other branch and drop its
        # record.
        if not unrestored and not pipeline_ops.operation_in_progress(workspace):
            pipeline_ops.git_status("checkout", restore_to)
        parked_on = _position()
        if parked_on != restore_to:
            unrestored.append(
                f"the workspace is left on '{parked_on or 'an unreadable HEAD'}', "
                f"expected '{restore_to}'"
            )

    if rewritten:
        rebased_tip = next((entry.rebased_tip for entry in started if entry.rebased_tip), "")
        problem = _put_back_source(rewritten, source_tip, rebased_tip)
        if problem:
            unrestored.append(problem)

    return "; ".join(unrestored)


def _left_on(restore_to: str, reason: str, first: str) -> str:
    """Say where the workspace is after a write that is done, and how to go back."""
    workspace = pipeline_ops.workspace_root()
    command = f"git -C {shlex.quote(str(workspace))} checkout {shlex.quote(restore_to)}"
    return (
        f"the write is done, but the checkout in {workspace} is left on "
        f"'{_position() or 'an unreadable HEAD'}' and was not put back on '{restore_to}', "
        f"because {reason}. {first}, then run '{command}'"
    )


def _return_to(restore_to: str) -> str:
    """Put the workspace back on *restore_to* after a write that is done.

    Switching away from an operation that someone started meanwhile would end it
    and carry its files along, so the checkout then stays where it is. Git can
    also refuse the switch, for example over a file that was edited meanwhile.
    The write stays done in both cases.

    Returns an empty string, or a sentence about where the checkout is left.
    """
    if _position() == restore_to:
        return ""
    try:
        operation = pipeline_ops.operation_in_progress(pipeline_ops.workspace_root())
    except pipeline_ops.PlanError as error:
        reason = f"git could not say whether an operation is open there ({_one_line(str(error))})"
        return _left_on(restore_to, reason, "Look at that directory")
    if operation:
        reason = (
            f"a {operation} was started there while the run was writing, and switching "
            "branches would end it"
        )
        return _left_on(restore_to, reason, "Finish or abort it")
    switched = pipeline_ops.git_status("checkout", restore_to)
    if _position() == restore_to:
        return ""
    reason = f"git would not switch back ({_one_line(switched.stderr)})"
    return _left_on(restore_to, reason, "Clear what is in the way")


def _show_on_the_run(line: str) -> None:
    """Print *line*, and show it on the run where the engine offers that."""
    print(line, flush=True)
    headline = os.environ.get("ARTALIZED_HEADLINE_FILE")
    if headline:
        with contextlib.suppress(OSError), Path(headline).open("a", encoding="utf-8") as stream:
            stream.write(f"{line}\n")


def _write(plan: dict[str, object]) -> None:
    """Apply *plan*, leaving the repository as it was found if it cannot land."""
    pipeline_ops.require_writable(plan)
    directories = [
        pipeline_ops.directory_of(branch) for branch in pipeline_ops.written_branches(plan)
    ]
    restore_to = _position()
    rewritten = _rewritten_source(plan)
    source_tip = ""
    if rewritten:
        source_tip = pipeline_ops.git("rev-parse", pipeline_ops.branch_reference(rewritten)).strip()

    started: list[StartedOperation] = []
    try:
        _apply(plan, started)
    except pipeline_ops.PlanError as error:
        unrestored = _restore(started, directories, restore_to, rewritten, source_tip)
        if unrestored:
            raise pipeline_ops.PlanError(
                f"the integration failed AND the repository could not be restored: "
                f"{unrestored}. The integration failed with: {error}"
            ) from error
        raise

    target = pipeline_ops.branch_reference(str(plan["target"]))
    landed = pipeline_ops.git("rev-parse", "--short", target).strip()
    left = _return_to(restore_to) if pipeline_ops.workspace_root() in directories else ""
    print(f"integrate: {plan['target']} is now at {landed}")
    if left:
        _show_on_the_run(f"integrate: {left}")


def main() -> None:
    try:
        plan = pipeline_ops.plan_of(pipeline_ops.read_payload())
    except (pipeline_ops.PlanError, ValueError) as error:
        pipeline_ops.fail(f"integrate: {error}")
        return

    print(f"integrate: {pipeline_ops.describe(plan)}")
    try:
        # The lock is taken around the whole write, and outside the recovery the
        # write itself performs: a run that cannot take it must not take back a
        # merge or a rebase that belongs to the holder.
        with pipeline_ops.exclusive_write(pipeline_ops.describe(plan)):
            _write(plan)
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return


if __name__ == "__main__":
    main()
