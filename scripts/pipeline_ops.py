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

"""Shared logic for the pack's pipeline node scripts.

Every git node the two pipelines reference is a small script that reads its
resolved inputs from stdin and writes its result to stdout. What they have in
common lives here: reading the input envelope, resolving the operation from the
pack's topology configuration, and the checks that nothing stands in the way of
the write.

The operation is derived, never accepted. A caller names a branch and a
direction; which branch it integrates with, and whether that lands as a merge, a
squash or a rebase, is the topology configuration's answer -- the same answer
the rendered graph labels the edge with.
"""

import contextlib
import errno
import fcntl
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import branch_topology

INTEGRATE = "integrate"
UPDATE = "update"

MERGE = "merge"
SQUASH = "squash"
REBASE = "rebase"

# When a run asks a person before it writes.
ASK_WHEN_UNSURE = "when_unsure"
ASK_ALWAYS = "always"
ASK_NEVER = "never"

_NAMED_CONFLICTS = 5

WRITE_LOCK_NAME = "branch-ops-write.lock"

_MERGE_TREE_CONFLICT_RETURNCODE = 1
_MERGE_TREE_USAGE_RETURNCODE = 128

# What git keeps in a working tree's git directory while an operation is open
# there, with the name a refusal gives it. The first one found is named, so a
# patch series is told apart from a rebase, and one cherry-pick from a series.
_OPERATION_MARKERS = (
    ("rebase-merge", "rebase"),
    ("rebase-apply/applying", "patch series (git am)"),
    ("rebase-apply", "rebase"),
    ("MERGE_HEAD", "merge"),
    ("CHERRY_PICK_HEAD", "cherry-pick"),
    ("REVERT_HEAD", "revert"),
    ("sequencer", "cherry-pick or revert"),
    ("BISECT_LOG", "bisect"),
)

# These two are refs, which git does not keep as files in every repository.
_OPERATION_REFERENCES = ("CHERRY_PICK_HEAD", "REVERT_HEAD")

# Where a rebase and a bisect record the branch they took HEAD off.
_DETACHING_OPERATIONS = (
    ("rebase-merge/head-name", "rebase"),
    ("rebase-apply/head-name", "rebase"),
    ("BISECT_START", "bisect"),
)


class PlanError(Exception):
    """An operation that cannot be resolved against this repository."""


class WorkspaceBusy(PlanError):
    """Another supervised write holds the workspace's single write slot.

    Contention is a scheduling condition rather than an environment fault, and a
    node treats the two differently -- a refused slot says nothing is wrong with
    the workspace, while an unreadable repository or an untakeable lock says the
    node could not look at it at all. Carrying that distinction on the exception
    keeps it from being inferred from an errno further up.
    """


def workspace_root() -> Path:
    """Return the workspace the node runs against.

    A script node is executed with the workspace as its working directory, and
    the pack reads exactly that repository -- the one the `git.refs` watch
    observes -- so the working directory is the whole answer.
    """
    return Path.cwd().resolve()


def git_directory() -> Path:
    """Return the workspace repository's git directory.

    The write lock lives here rather than in the worktree: it is present in every
    repository, it is never part of the working tree a supervised write mutates,
    and it is never reported by `git status`.
    """
    completed = _git(workspace_root(), "rev-parse", "--absolute-git-dir")
    if completed.returncode != 0:
        raise PlanError(f"the workspace is not a git repository: {completed.stderr.strip()}")
    return Path(completed.stdout.strip())


def _describe_holder(descriptor: int) -> str:
    """Return the description the current holder recorded, for the refusal message.

    The record is diagnostic only: it is read after the acquisition has already
    been refused, so a missing, truncated or unparseable record never changes
    the decision -- it only costs the refusal its detail.
    """
    try:
        with open(descriptor, "r", encoding="utf-8", closefd=False) as handle:
            record = json.loads(handle.read())
    except (OSError, ValueError):
        return "unknown"
    if not isinstance(record, dict):
        return "unknown"
    return str(record.get("description", "unknown"))


def _take_lock(path: Path, description: str) -> int:
    """Return a descriptor holding *path*'s advisory lock, or raise PlanError.

    Ownership is the kernel's answer, not one inferred from the file's content:
    `flock` is granted to exactly one descriptor at a time and is released when
    the holder closes it or dies, whatever pid namespace it ran in. So there is
    no liveness heuristic to get wrong, no stale file to reclaim, and no window
    in which the lock path exists without a holder having been decided.

    Only a refused grant is contention. Every other failure -- a lock path that
    cannot be opened at all, a `flock` refused for a reason other than a live
    holder, a record that cannot be written -- is an environment fault, and each
    is translated into a plain PlanError here rather than escaping as a bare
    OSError a caller would have to classify by errno.
    """
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError as error:
        raise PlanError(f"the workspace write lock could not be opened: {error}") from None
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno not in (errno.EACCES, errno.EAGAIN):
            os.close(descriptor)
            raise PlanError(f"the workspace write lock could not be taken: {error}") from None
        holder = _describe_holder(descriptor)
        os.close(descriptor)
        raise WorkspaceBusy(
            f"another supervised write is in progress ({holder}); "
            "this run will not touch the working tree while it holds the workspace"
        ) from None
    try:
        os.ftruncate(descriptor, 0)
        os.write(
            descriptor,
            json.dumps({"pid": os.getpid(), "description": description}).encode("utf-8"),
        )
    except OSError as error:
        # The grant is already held on this descriptor, so it has to be closed
        # here: leaking it would hold the workspace's single write slot for the
        # life of the process while no block is running under it.
        os.close(descriptor)
        raise PlanError(f"the workspace write lock could not be recorded: {error}") from None
    return descriptor


@contextlib.contextmanager
def exclusive_write(description: str) -> Iterator[None]:
    """Hold the workspace's single write slot for the duration of the block.

    Every write node mutates one shared working tree -- HEAD, the index and the
    local refs -- so two supervised runs against one workspace would interleave
    destructively: one run's restore would checkout the branch the other run
    happened to leave at HEAD, and one run's failure handler would abort the
    other run's half-applied merge. The engine's run lane does not serialize
    them (it is keyed per pipeline, so an `integrate` run and an `update` run
    each get their own), so the exclusion is pack-owned and taken here.

    The lock file is never unlinked. The exclusion is the advisory lock on the
    open descriptor, not the file's presence, so removing the path would only
    let a later writer create a second, independently-locked file at the same
    name while a holder still holds the first.

    It is deliberately held only across the write itself. The read-only nodes --
    precheck, tests, review, gate -- and the human turn an escalation waits on
    run outside it, so an outstanding escalation never holds the workspace for
    the minutes or hours a human may take to answer.
    """
    descriptor = _take_lock(git_directory() / WRITE_LOCK_NAME, description)
    try:
        yield
    finally:
        os.close(descriptor)


def read_payload() -> dict[str, Any]:
    """Return the node's resolved inputs, from the file the engine names.

    The file always holds the whole input map. Stdin does not: a node with one
    declared input receives that input's bare value there.
    """
    return json.loads(Path(os.environ["ARTALIZED_INPUT_FILE"]).read_text())


def load_plan(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the plan a downstream node was handed by the precheck node."""
    plan = payload.get("plan")
    if isinstance(plan, dict):
        return plan
    if isinstance(plan, str) and plan.strip():
        return json.loads(plan)
    raise PlanError("no resolved plan reached this node")


def plan_of(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the resolved plan for *payload*, deriving it when none was handed on.

    Only the node directly downstream of the precheck receives its plan as an
    input: the engine activates every consumer of a producer as soon as that
    producer completes, so a node that referenced the precheck's output would run
    the moment the precheck did, ahead of the review and the gate. Every later
    node therefore carries the trigger's own `branch_id` and the pipeline's
    `direction` -- pipeline-scoped references, which create no edge -- and
    re-derives the same plan from them. The derivation is a pure read of the
    repository and the pack's topology configuration, so it answers identically
    wherever in the graph it runs.
    """
    if payload.get("plan"):
        return load_plan(payload)
    return resolve_plan(
        str(payload.get("branch_id", "")).strip(),
        str(payload.get("direction", "")).strip(),
    )


def last_json_object(text: str) -> dict[str, Any] | None:
    """Return the last complete JSON object in *text*, or None when there is none.

    An agent's output channel is its transcript, so the review it reports arrives
    as the last object in whatever it said on the way there.
    """
    depth = 0
    end = -1
    for index in range(len(text) - 1, -1, -1):
        character = text[index]
        if character == "}":
            if depth == 0:
                end = index
            depth += 1
        elif character == "{":
            depth -= 1
            if depth == 0 and end != -1:
                try:
                    decoded = json.loads(text[index:end + 1])
                except json.JSONDecodeError:
                    end = -1
                    continue
                return decoded if isinstance(decoded, dict) else None
    return None


def review_of(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the review the AI node reported, from *payload*.

    The review arrives on the agent node's output channel, which carries the
    agent's own text rather than the typed values the contract declares: the
    engine writes those to the run's variable store and its own reference syntax
    would reach them, but a contract-based agent may not restate its outputs on
    the node and startup validation refuses the reference without that
    restatement. The contract therefore also requires the review as a JSON object
    in the agent's final message, which is what is read here. A payload carrying
    the keys directly is accepted too, which keeps the node drivable outside a
    run.
    """
    review = payload.get("review")
    if isinstance(review, str):
        review = last_json_object(review)
    if not isinstance(review, dict):
        review = {}
    return {
        "confidence": review.get("confidence", payload.get("confidence")),
        "summary": review.get("summary", payload.get("summary")),
    }


def configuration() -> dict[str, Any]:
    """Return the pack configuration, workspace overrides applied."""
    return branch_topology.load_configuration(workspace_root())


def resolve_plan(branch_id: str, direction: str) -> dict[str, Any]:
    """Return the operation *direction* on *branch_id* resolves to.

    Args:
        branch_id: The branch the caller named on the trigger.
        direction: Either `integrate` (the branch lands in its parent) or
            `update` (the parent's commits come into the branch).

    Returns:
        The resolved plan: the branch, its derived parent and type, the derived
        strategy, and the source, target and operation the git nodes act on.

    Raises:
        PlanError: If the direction is unknown, the branch is absent, or the
            branch has no derived parent to act against.
    """
    if direction not in (INTEGRATE, UPDATE):
        raise PlanError(f"unknown direction '{direction}'")
    if not branch_id:
        raise PlanError("no branch was named on the trigger")

    settings = configuration()
    source = branch_topology.GitSource(workspace_root())
    topology = branch_topology.resolve_branch_topology(source, settings, branch_id)
    if topology is None:
        raise PlanError(f"branch '{branch_id}' does not exist in this repository")
    if topology["parentId"] is None:
        raise PlanError(f"branch '{branch_id}' has no derived parent to act against")

    strategy = topology["strategy"] or MERGE
    if direction == INTEGRATE:
        from_branch, to_branch = topology["name"], topology["parentId"]
        operation = strategy
    else:
        from_branch, to_branch = topology["parentId"], topology["name"]
        # An update never squashes: collapsing the parent's history into the
        # branch would rewrite commits the branch shares with everything else
        # under that parent. A squash topology updates by merge.
        operation = REBASE if strategy == REBASE else MERGE

    return {
        "branchId": branch_id,
        "branch": topology["name"],
        "parent": topology["parentId"],
        "type": topology["type"],
        "strategy": strategy,
        "direction": direction,
        "source": from_branch,
        "target": to_branch,
        "operation": operation,
    }


def approval_mode(payload: dict[str, Any]) -> str:
    """Return when the caller wants this run to ask a person.

    The caller may choose this, because the caller is also who answers: whoever
    can start a run can approve it. Failing tests and conflicts stop a run in
    every mode.
    """
    mode = str(payload.get("approval") or ASK_WHEN_UNSURE).strip()
    if mode not in (ASK_WHEN_UNSURE, ASK_ALWAYS, ASK_NEVER):
        raise PlanError(f"unknown approval mode '{mode}'")
    return mode


def directory_of(branch: str) -> Path:
    """Return the working tree to write *branch* in.

    Git allows a branch in one working tree only, so a branch that is open in a
    linked worktree is written there. Any other branch is written in the
    workspace, which checks it out for as long as that takes.
    """
    path = None
    for line in git("worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree "))
        elif line == f"branch refs/heads/{branch}" and path is not None:
            return path
    return workspace_root()


def written_branches(plan: dict[str, Any]) -> list[str]:
    """Return the branches that *plan* checks out, in the order it does."""
    if plan["direction"] == INTEGRATE and plan["operation"] == REBASE:
        return [str(plan["source"]), str(plan["target"])]
    return [str(plan["target"])]


def git_directory_of(directory: Path) -> Path:
    """Return the git directory of the working tree at *directory*."""
    return Path(git("rev-parse", "--absolute-git-dir", directory=directory).strip())


def _marker_is_present(directory: Path, git_directory: Path, marker: str) -> bool:
    """Return whether git keeps *marker* for the working tree at *directory*."""
    if (git_directory / marker).exists():
        return True
    if marker not in _OPERATION_REFERENCES:
        return False
    return _git(directory, "rev-parse", "--verify", "--quiet", marker).returncode == 0


def operation_in_progress(directory: Path) -> str:
    """Return the name of the git operation that is open in *directory*, or an empty string.

    A merge, a rebase, a cherry-pick, a revert, a patch series and a bisect each
    belong to whoever started them. A run that switched the branch under one, or
    that cleaned up after itself in the same working tree, would end it or leave
    it pointing at the wrong branch.
    """
    git_directory = git_directory_of(directory)
    names = [
        name
        for marker, name in _OPERATION_MARKERS
        if _marker_is_present(directory, git_directory, marker)
    ]
    return names[0] if names else ""


def _working_trees() -> list[Path]:
    """Return every working tree of the repository that is present on disk."""
    listed = [
        Path(line.removeprefix("worktree "))
        for line in git("worktree", "list", "--porcelain").splitlines()
        if line.startswith("worktree ")
    ]
    return [directory for directory in listed if directory.is_dir()]


def _operation_holding(branch: str, directory: Path) -> str:
    """Return the operation in *directory* that took HEAD off *branch*, or an empty string.

    A rebase and a bisect detach HEAD, so git no longer lists the branch as
    checked out there, but it still refuses to check it out anywhere else.

    A working tree whose git directory cannot be read holds nothing that can be
    looked up; git itself still guards the branches it knows to be in use there.
    """
    found = _git(directory, "rev-parse", "--absolute-git-dir")
    if found.returncode != 0:
        return ""
    git_directory = Path(found.stdout.strip())
    names = []
    for record, name in _DETACHING_OPERATIONS:
        path = git_directory / record
        if path.is_file() and path.read_text().strip().removeprefix("refs/heads/") == branch:
            names.append(name)
    return names[0] if names else ""


def require_no_operation(branch: str, directory: Path) -> None:
    """Refuse to write *branch* in *directory* while a git operation is open in the way.

    Any operation that is open in *directory* counts, whatever branch it is on:
    the write checks *branch* out there. A rebase or a bisect of *branch* counts
    in every working tree.
    """
    operation = operation_in_progress(directory)
    if operation:
        raise PlanError(
            f"a {operation} is in progress in {directory}, and '{branch}' has to be written "
            "there. Finish or abort it, then run again. Nothing was changed"
        )
    for working_tree in _working_trees():
        operation = _operation_holding(branch, working_tree)
        if operation:
            raise PlanError(
                f"a {operation} of '{branch}' is in progress in {working_tree}. "
                "Finish or abort it, then run again. Nothing was changed"
            )


def require_writable(plan: dict[str, Any]) -> None:
    """Refuse *plan* when it could not be written, before anyone is asked about it.

    Untracked files are not uncommitted changes: an Artalized workspace always
    carries its own `.artalized/` directory, which the repository does not track,
    and no merge or rebase touches a path git is not following. Only tracked
    modifications can be lost by a supervised write, so only those refuse it.

    An operation that is open where the write happens refuses it first: its
    message says what to finish, where the one about uncommitted changes would
    tell the user to stash the half of a merge.
    """
    for branch in written_branches(plan):
        directory = directory_of(branch)
        if not os.access(directory, os.W_OK):
            raise PlanError(
                f"'{branch}' is open in the worktree {directory}, which this run cannot "
                "write to. Switch that worktree to another branch, or run "
                "'git worktree prune' if it no longer exists"
            )
        require_no_operation(branch, directory)
        if git("status", "--porcelain", "--untracked-files=no", directory=directory).strip():
            raise PlanError(
                f"{directory} has uncommitted changes, and '{branch}' has to be written "
                "there. Commit or stash them first"
            )


def require_no_conflict(plan: dict[str, Any]) -> None:
    """Refuse *plan* when the two branches conflict, writing nothing.

    No approval resolves a conflict, so nobody is asked about one.
    """
    files = _conflicting_files(plan)
    if files is None:
        return
    named = ", ".join(files[:_NAMED_CONFLICTS])
    if len(files) > _NAMED_CONFLICTS:
        named += f" and {len(files) - _NAMED_CONFLICTS} more"
    raise PlanError(
        f"{plan['source']} and {plan['target']} conflict"
        f"{f' in {named}' if named else ''}. Nothing was changed. "
        f"Merge {plan['source']} into {plan['target']} by hand to resolve it"
    )


def _conflicting_files(plan: dict[str, Any]) -> list[str] | None:
    """Return the files in conflict, as far as git names them, or None without one.

    The check merges the two trees in memory. `git merge-tree --write-tree`
    answers by exit status on any git that knows it; an older git answers by
    printing conflict markers into its diff, which is what the fallback reads.
    """
    repository = workspace_root()
    probe = _git(
        repository,
        "merge-tree", "--write-tree", "--name-only", "--no-messages",
        plan["target"], plan["source"],
    )
    if probe.returncode == 0:
        return None
    if probe.returncode == _MERGE_TREE_CONFLICT_RETURNCODE:
        # The first line is the merged tree.
        return probe.stdout.splitlines()[1:]
    if probe.returncode != _MERGE_TREE_USAGE_RETURNCODE:
        raise PlanError(f"conflict check failed: {probe.stderr.strip()}")

    base = _git(repository, "merge-base", plan["target"], plan["source"])
    if base.returncode != 0:
        raise PlanError(f"conflict check failed: {base.stderr.strip()}")
    legacy = _git(
        repository, "merge-tree", base.stdout.strip(), plan["target"], plan["source"]
    )
    if legacy.returncode != 0:
        raise PlanError(f"conflict check failed: {legacy.stderr.strip()}")
    return [] if "<<<<<<<" in legacy.stdout else None


def describe(plan: dict[str, Any]) -> str:
    """Return the one-line human description of *plan*."""
    return (
        f"{plan['direction']} {plan['source']} -> {plan['target']} "
        f"as {plan['operation']}"
    )


def git(*arguments: str, directory: Path | None = None) -> str:
    """Run one git command, in the workspace by default, raising on a non-zero exit."""
    completed = _git(directory or workspace_root(), *arguments)
    if completed.returncode != 0:
        raise PlanError(f"git {' '.join(arguments)} failed: {completed.stderr.strip()}")
    return completed.stdout


def git_status(
    *arguments: str, directory: Path | None = None
) -> subprocess.CompletedProcess:
    """Run one git command, in the workspace by default, and return the whole result."""
    return _git(directory or workspace_root(), *arguments)


def _git(repository: Path, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        # A diff can hold bytes that are not UTF-8.
        errors="replace",
        check=False,
    )


def fail(message: str) -> None:
    """Report *message* on stderr and end the node as failed."""
    print(message, file=sys.stderr)
    sys.exit(1)
