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
"""Tests of the rebase node scripts: which checkout the rebase runs in, what is refused, and that a
run keeps what the caller has not committed."""

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

_CHECK = (
    Path(__file__).resolve().parents[1]
    / "nodes"
    / "rebase"
    / "scripts"
    / "check-preconditions.sh"
)


def _git(*arguments: str, cwd: Path) -> str:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@test.com")
    return subprocess.run(
        ["git", *identity, *arguments], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A checkout on ``master`` whose ``feature`` branch is one commit ahead."""
    remote = tmp_path / "remote.git"
    checkout = tmp_path / "workspace"
    _git("init", "--quiet", "--bare", "-b", "master", str(remote), cwd=tmp_path)
    _git("init", "--quiet", "-b", "master", str(checkout), cwd=tmp_path)
    # The node scripts run git themselves, so the identity cannot come from `_git` alone, and a
    # test machine need not have one of its own.
    _git("config", "user.name", "Test", cwd=checkout)
    _git("config", "user.email", "test@test.com", cwd=checkout)
    _git("remote", "add", "origin", str(remote), cwd=checkout)
    (checkout / ".git" / "info" / "exclude").write_text(".worktrees/\n")
    (checkout / "base.txt").write_text("base")
    _git("add", ".", cwd=checkout)
    _git("commit", "--quiet", "-m", "chore: base", cwd=checkout)
    _git("push", "--quiet", "origin", "master", cwd=checkout)
    _git("checkout", "--quiet", "-b", "feature", cwd=checkout)
    (checkout / "feature.txt").write_text("feature")
    _git("add", ".", cwd=checkout)
    _git("commit", "--quiet", "-m", "feat: feature", cwd=checkout)
    _git("checkout", "--quiet", "master", cwd=checkout)
    return checkout


def _check(
    workspace: Path, source: str, run: str = "run-1"
) -> tuple[subprocess.CompletedProcess, dict]:
    """Run the first step as the run `run`; an empty `run` is an engine that gives no run id."""
    output_file = workspace.parent / "outputs.json"
    output_file.unlink(missing_ok=True)
    environment = {**os.environ, "ARTALIZED_OUTPUT_FILE": str(output_file)}
    environment.pop("ARTALIZED_RUN_ID", None)
    environment.pop("ARTALIZED_RETRY_BUDGET_RUN_ID", None)
    if run:
        environment["ARTALIZED_RUN_ID"] = run
    result = subprocess.run(
        [str(_CHECK)],
        cwd=workspace,
        input=json.dumps({"source_branch": source, "target_branch": "master"}),
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    outputs = json.loads(output_file.read_text()) if output_file.exists() else {}
    return result, outputs


def test_a_branch_open_nowhere_is_checked_out_in_the_workspace(workspace):
    result, outputs = _check(workspace, "feature")

    assert result.returncode == 0, result.stderr
    assert outputs == {
        "source_branch": "feature",
        "target_branch": "master",
        "directory": str(workspace),
    }
    assert _git("branch", "--show-current", cwd=workspace) == "feature"


def test_without_a_source_branch_the_current_branch_is_used(workspace):
    _git("checkout", "--quiet", "feature", cwd=workspace)

    result, outputs = _check(workspace, "")

    assert result.returncode == 0, result.stderr
    assert outputs["source_branch"] == "feature"
    assert outputs["directory"] == str(workspace)


def test_a_branch_open_in_a_worktree_is_used_there(workspace):
    worktree = workspace / ".worktrees" / "with space"
    _git("worktree", "add", "--quiet", str(worktree), "feature", cwd=workspace)

    result, outputs = _check(workspace, "feature")

    assert result.returncode == 0, result.stderr
    assert outputs["directory"] == str(worktree)
    assert _git("branch", "--show-current", cwd=workspace) == "master"


def test_uncommitted_changes_in_the_worktree_are_refused(workspace):
    worktree = workspace / ".worktrees" / "feature"
    _git("worktree", "add", "--quiet", str(worktree), "feature", cwd=workspace)
    (worktree / "feature.txt").write_text("changed")

    result, outputs = _check(workspace, "feature")

    assert result.returncode == 1
    assert f"working tree '{worktree}' is dirty" in result.stderr
    assert not outputs


def test_a_worktree_outside_the_workspace_is_refused_with_the_way_out(workspace):
    worktree = workspace.parent / "elsewhere"
    _git("worktree", "add", "--quiet", str(worktree), "feature", cwd=workspace)

    result, outputs = _check(workspace, "feature")

    assert result.returncode == 1
    assert f"open in the worktree '{worktree}', which this run cannot reach" in result.stderr
    assert "git worktree move" in result.stderr
    assert not outputs


# --- What is not committed, and what is in progress, survives a run ---------------------------
#
# The rebase works in the caller's own checkout, and an agent can work between its first and its
# last step. These tests run the steps one by one and change the checkout in between.

_SCRIPTS = _CHECK.parent
_OPERATIONS = ("rebase", "merge", "cherry-pick", "revert", "bisect")


def _step(
    script: str,
    directory: Path,
    run: str = "run-1",
    changes: dict[str, str | None] | None = None,
) -> subprocess.CompletedProcess:
    """Run one of the steps that follow the precondition check, in `directory`, as the run
    `run`. `changes` sets variables in the environment of the step, or removes one with None."""
    merged = {
        **os.environ,
        "ARTALIZED_INPUT_directory": str(directory),
        "ARTALIZED_INPUT_target_branch": "master",
        "ARTALIZED_RUN_ID": run,
        **(changes or {}),
    }
    environment = {name: value for name, value in merged.items() if value is not None}
    return subprocess.run(
        [str(_SCRIPTS / script)],
        cwd=directory,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def _advance_master(workspace: Path) -> None:
    """Give `origin/master` a commit the feature branch does not have, so the rebase moves it."""
    (workspace / "advance.txt").write_text("advance")
    _git("add", ".", cwd=workspace)
    _git("commit", "--quiet", "-m", "chore: advance", cwd=workspace)
    _git("push", "--quiet", "origin", "master", cwd=workspace)


def _run_to_the_apply(workspace: Path) -> Path:
    """Run every step before the apply and return the checkout the run works in."""
    _advance_master(workspace)
    result, outputs = _check(workspace, "feature")
    assert result.returncode == 0, result.stderr
    directory = Path(outputs["directory"])
    for script in ("create-temp-branch.sh", "attempt-rebase.sh"):
        result = _step(script, directory)
        assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"status": "clean"}
    return directory


def _uncommitted(directory: Path) -> str:
    """Everything in `directory` that is not committed: the status and both diffs."""
    return "\n".join(
        [
            _git("status", "--porcelain", "--ignored", cwd=directory),
            _git("diff", cwd=directory),
            _git("diff", "--cached", cwd=directory),
        ]
    )


def _make_uncommitted_changes(directory: Path) -> None:
    """One change of every kind: not staged, staged, a staged new file, a staged deletion,
    an untracked file and an ignored file."""
    with (directory / "base.txt").open("a") as handle:
        handle.write("\nnot staged")
    (directory / "feature.txt").write_text("staged")
    (directory / "staged-new.txt").write_text("staged new file")
    _git("add", "feature.txt", "staged-new.txt", cwd=directory)
    _git("rm", "--quiet", "advance.txt", cwd=directory)
    (directory / "untracked.txt").write_text("untracked")
    exclude = Path(_git("rev-parse", "--git-path", "info/exclude", cwd=directory))
    with (directory / exclude).open("a") as handle:
        handle.write("ignored.txt\n")
    (directory / "ignored.txt").write_text("ignored")


def _start_operation(workspace: Path, operation: str) -> None:
    """Leave `operation` in progress on `master` in `workspace`."""
    _diverge(workspace, "master")
    _begin_operation(workspace, operation)


def _diverge(workspace: Path, branch: str) -> None:
    """Give `branch` and a new branch `side` one commit each that conflict with each other."""
    _git("checkout", "--quiet", branch, cwd=workspace)
    _git("checkout", "--quiet", "-b", "side", cwd=workspace)
    (workspace / "base.txt").write_text("side")
    _git("commit", "--quiet", "-am", "chore: side", cwd=workspace)
    _git("checkout", "--quiet", branch, cwd=workspace)
    (workspace / "base.txt").write_text("ours")
    _git("commit", "--quiet", "-am", "chore: ours", cwd=workspace)


def _begin_operation(workspace: Path, operation: str) -> None:
    """Start `operation` against the branch `side` and leave it in progress."""
    commands = {
        "rebase": [("rebase", "side")],
        "merge": [("merge", "side")],
        "cherry-pick": [("cherry-pick", "side")],
        "empty cherry-pick": [("cherry-pick", "HEAD")],
        "revert": [("revert", "--no-commit", "HEAD")],
        "bisect": [("bisect", "start"), ("bisect", "bad")],
    }
    for command in commands[operation]:
        subprocess.run(["git", *command], cwd=workspace, capture_output=True, check=False)


def _operation_state(workspace: Path) -> str:
    """What an operation in progress consists of: where HEAD is, the status, the open markers."""
    markers = ("rebase-merge", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG")
    present = [marker for marker in markers if (workspace / ".git" / marker).exists()]
    assert present, "no operation is in progress"
    return "\n".join(
        [
            _git("rev-parse", "HEAD", cwd=workspace),
            _git("status", "--porcelain", cwd=workspace),
            *present,
        ]
    )


@pytest.mark.parametrize("held_in", ["the workspace", "a worktree"])
def test_changes_made_while_the_run_waits_survive_the_apply(workspace, held_in):
    if held_in == "a worktree":
        _git(
            "worktree",
            "add",
            "--quiet",
            str(workspace / ".worktrees" / "f"),
            "feature",
            cwd=workspace,
        )
    directory = _run_to_the_apply(workspace)
    _make_uncommitted_changes(directory)
    before = _uncommitted(directory)

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 0, result.stderr
    assert _uncommitted(directory) == before
    assert "were kept as they are" in result.stderr
    assert _git("branch", "--show-current", cwd=directory) == "feature"
    _git("merge-base", "--is-ancestor", "origin/master", "feature", cwd=directory)
    assert _git("branch", "--list", "feature-rebase", cwd=directory) == ""


@pytest.mark.parametrize("operation", _OPERATIONS)
def test_an_operation_in_progress_stops_the_run_before_anything_changes(workspace, operation):
    _start_operation(workspace, operation)
    before = _operation_state(workspace)

    result, outputs = _check(workspace, "feature")

    assert result.returncode == 1
    assert f"a {operation} is in progress in '{workspace}'" in result.stderr
    assert "Finish or abort it, then run rebase again." in result.stderr
    assert not outputs
    assert _operation_state(workspace) == before
    assert not (workspace / ".git" / "artalized-rebase.state").exists()


@pytest.mark.parametrize("change", ["a tracked file", "an untracked file"])
def test_a_change_made_before_the_rebase_starts_stops_the_run(workspace, change):
    _advance_master(workspace)
    assert _check(workspace, "feature")[0].returncode == 0
    assert _step("create-temp-branch.sh", workspace).returncode == 0
    name = "base.txt" if change == "a tracked file" else "new.txt"
    (workspace / name).write_text("changed during the run")
    feature = _git("rev-parse", "feature", cwd=workspace)

    result = _step("attempt-rebase.sh", workspace)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "so the rebase was not started" in result.stderr
    assert "git checkout feature" in result.stderr
    assert "git branch -d feature-rebase" in result.stderr
    assert (workspace / name).read_text() == "changed during the run"
    assert _git("rev-parse", "feature", "feature-rebase", cwd=workspace).split() == [feature] * 2


def test_a_rebase_the_caller_started_during_the_run_is_not_aborted(workspace):
    assert _check(workspace, "feature")[0].returncode == 0
    assert _step("create-temp-branch.sh", workspace).returncode == 0
    _start_operation(workspace, "rebase")
    before = _operation_state(workspace)

    result = _step("attempt-rebase.sh", workspace)

    assert result.returncode == 1
    assert result.stdout == ""
    assert (
        f"a rebase is in progress in '{workspace}', so the rebase was not started" in result.stderr
    )
    assert "go back with 'git checkout feature'" in result.stderr
    assert "'git branch -d feature-rebase'" in result.stderr
    assert "branch -D" not in result.stderr
    assert _operation_state(workspace) == before


def test_an_operation_started_during_the_run_stops_the_apply(workspace):
    directory = _run_to_the_apply(workspace)
    _git("checkout", "--quiet", "-b", "side", "master", cwd=directory)
    (directory / "feature.txt").write_text("side")
    _git("add", "feature.txt", cwd=directory)
    _git("commit", "--quiet", "-m", "feat: side", cwd=directory)
    _git("checkout", "--quiet", "feature-rebase", cwd=directory)
    subprocess.run(["git", "cherry-pick", "side"], cwd=directory, capture_output=True, check=False)
    (directory / "feature.txt").write_text("resolved")
    _git("add", "feature.txt", cwd=directory)
    before = _operation_state(directory)
    feature = _git("rev-parse", "feature", cwd=directory)

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 1
    assert f"a cherry-pick is in progress in '{directory}'" in result.stderr
    assert "so the rebase was not applied" in result.stderr
    assert "Your files and 'feature' are unchanged." in result.stderr
    _assert_warns_before_delete(result.stderr)
    assert _operation_state(directory) == before
    assert (directory / "feature.txt").read_text() == "resolved"
    assert _git("rev-parse", "feature", cwd=directory) == feature
    assert _git("branch", "--show-current", cwd=directory) == "feature-rebase"


def test_a_commit_made_on_the_branch_during_the_run_stops_the_apply(workspace):
    directory = _run_to_the_apply(workspace)
    second = workspace.parent / "second"
    _git("worktree", "add", "--quiet", str(second), "feature", cwd=workspace)
    (second / "late.txt").write_text("late")
    _git("add", ".", cwd=second)
    _git("commit", "--quiet", "-m", "feat: late", cwd=second)
    _git("worktree", "remove", str(second), cwd=workspace)
    late = _git("rev-parse", "feature", cwd=workspace)
    (directory / "base.txt").write_text("edited during the run")

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 1
    assert "'feature' moved while rebase ran" in result.stderr
    assert "so the rebase was not applied" in result.stderr
    _assert_warns_before_delete(result.stderr)
    assert _git("rev-parse", "feature", cwd=workspace) == late
    assert (directory / "base.txt").read_text() == "edited during the run"
    assert _git("branch", "--show-current", cwd=directory) == "feature-rebase"


@pytest.mark.parametrize("other", ["master", "other-rebase"])
def test_switching_branches_during_the_run_stops_the_apply(workspace, other):
    directory = _run_to_the_apply(workspace)
    _git("branch", "other", "master~1", cwd=directory)
    if other == "other-rebase":
        _git("branch", "other-rebase", "master", cwd=directory)
    _git("checkout", "--quiet", other, cwd=directory)
    (directory / "base.txt").write_text("edited on the other branch")
    branches = _git("for-each-ref", "refs/heads", cwd=directory)

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 1
    assert f"is on '{other}' and no longer on 'feature-rebase'" in result.stderr
    assert "so the rebase was not applied" in result.stderr
    _assert_warns_before_delete(result.stderr)
    assert (directory / "base.txt").read_text() == "edited on the other branch"
    assert _git("for-each-ref", "refs/heads", cwd=directory) == branches
    assert _git("branch", "--show-current", cwd=directory) == other


def test_switching_branches_before_the_rebase_starts_stops_the_run(workspace):
    _git("branch", "other", "master", cwd=workspace)
    assert _check(workspace, "feature")[0].returncode == 0
    _git("checkout", "--quiet", "other", cwd=workspace)
    branches = _git("for-each-ref", "refs/heads", cwd=workspace)

    result = _step("create-temp-branch.sh", workspace)

    assert result.returncode == 1
    assert (
        "is on 'other' and no longer on 'feature', so the rebase was not started" in result.stderr
    )
    assert _git("for-each-ref", "refs/heads", cwd=workspace) == branches
    assert _git("branch", "--show-current", cwd=workspace) == "other"


def test_a_user_who_has_git_move_refs_in_a_rebase_can_still_rebase(workspace):
    _git("config", "rebase.updateRefs", "true", cwd=workspace)
    feature = _git("rev-parse", "feature", cwd=workspace)
    directory = _run_to_the_apply(workspace)
    assert _git("rev-parse", "feature", cwd=directory) == feature

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 0, result.stderr
    assert _git("rev-parse", "feature", cwd=directory) != feature
    _git("merge-base", "--is-ancestor", "origin/master", "feature", cwd=directory)


def _assert_not_applied(result: subprocess.CompletedProcess, directory: Path, feature: str) -> None:
    """The apply gave up: the source branch is where it was and the checkout on the copy."""
    assert result.returncode == 1
    assert "so the rebase was not applied" in result.stderr
    assert "Your files and 'feature' are unchanged." in result.stderr
    assert "The rebased commits are on 'feature-rebase'." in result.stderr
    assert (
        "Once the reason git gives is resolved, go back with 'git checkout feature'."
        in result.stderr
    )
    _assert_warns_before_delete(result.stderr)
    assert _git("rev-parse", "feature", cwd=directory) == feature
    assert _git("branch", "--show-current", cwd=directory) == "feature-rebase"


@pytest.mark.parametrize("operation", ["rebase", "bisect"])
def test_a_source_branch_that_is_busy_in_another_worktree_is_not_moved(workspace, operation):
    directory = _run_to_the_apply(workspace)
    second = workspace.parent / "second"
    _git("worktree", "add", "--quiet", str(second), "feature", cwd=workspace)
    feature = _git("rev-parse", "feature", cwd=workspace)
    if operation == "rebase":
        environment = {**os.environ, "GIT_SEQUENCE_EDITOR": "sed -i 1s/^pick/edit/"}
        subprocess.run(
            ["git", "rebase", "-i", "HEAD~1"],
            cwd=second,
            env=environment,
            capture_output=True,
            check=True,
        )
    else:
        # A bisect detaches HEAD to test an older commit; git still holds the branch for it.
        _git("bisect", "start", cwd=second)
        _git("checkout", "--quiet", "HEAD~1", cwd=second)

    result = _step("apply-to-working.sh", directory)

    _assert_not_applied(result, directory, feature)
    if operation == "rebase":
        _git("rebase", "--continue", cwd=second)
        assert _git("branch", "--show-current", cwd=second) == "feature"
    else:
        _git("bisect", "reset", cwd=second)
        assert _git("rev-parse", "HEAD", cwd=second) == feature


def test_a_failing_checkout_hook_does_not_fail_the_apply(workspace):
    directory = _run_to_the_apply(workspace)
    hook = workspace / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    (directory / "base.txt").write_text("edited during the run")

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 0, result.stderr
    assert _git("branch", "--show-current", cwd=directory) == "feature"
    assert _git("branch", "--list", "feature-rebase", cwd=directory) == ""
    assert (directory / "base.txt").read_text() == "edited during the run"


def test_an_unmerged_index_stops_the_apply_with_the_source_branch_unmoved(workspace):
    directory = _run_to_the_apply(workspace)
    (directory / "base.txt").write_text("stashed")
    _git("stash", "push", "--quiet", cwd=directory)
    (directory / "base.txt").write_text("committed")
    _git("commit", "--quiet", "-am", "chore: on the copy", cwd=directory)
    subprocess.run(["git", "stash", "pop"], cwd=directory, capture_output=True, check=False)
    status = _git("status", "--porcelain", cwd=directory)
    assert status.startswith("UU ")
    feature = _git("rev-parse", "feature", cwd=directory)

    result = _step("apply-to-working.sh", directory)

    _assert_not_applied(result, directory, feature)
    assert _git("status", "--porcelain", cwd=directory) == status


@pytest.mark.parametrize("operation", [*_OPERATIONS, "empty cherry-pick"])
def test_an_operation_started_before_the_copy_is_made_stops_the_run(workspace, operation):
    _diverge(workspace, "feature")
    assert _check(workspace, "feature")[0].returncode == 0
    _begin_operation(workspace, operation)
    if _git("diff", "--name-only", "--diff-filter=U", cwd=workspace):
        # Resolved and staged: git would now let a branch switch cancel the operation.
        (workspace / "base.txt").write_text("resolved")
        _git("add", "base.txt", cwd=workspace)
    before = _operation_state(workspace)

    result = _step("create-temp-branch.sh", workspace)

    name = operation.removeprefix("empty ")
    assert result.returncode == 1
    assert f"a {name} is in progress in '{workspace}', so the rebase" in result.stderr
    assert "Nothing was changed. Finish or abort it, then run rebase again." in result.stderr
    assert _operation_state(workspace) == before
    assert _git("branch", "--list", "feature-rebase", cwd=workspace) == ""


def _assert_warns_before_delete(message: str) -> None:
    warning = (
        "Commits you made on 'feature-rebase' are deleted with it; "
        "copy them to another branch first."
    )
    assert warning in message
    assert message.index(warning) < message.index("git branch -D feature-rebase")


def test_following_the_way_back_keeps_a_commit_made_on_the_copy(workspace):
    assert _check(workspace, "feature")[0].returncode == 0
    assert _step("create-temp-branch.sh", workspace).returncode == 0
    (workspace / "late.txt").write_text("late")
    _git("add", ".", cwd=workspace)
    _git("commit", "--quiet", "-m", "feat: late", cwd=workspace)
    late = _git("rev-parse", "HEAD", cwd=workspace)
    (workspace / "base.txt").write_text("edited during the run")

    result = _step("attempt-rebase.sh", workspace)

    commands = [line.split() for line in result.stderr.splitlines() if line.startswith("  git ")]
    assert commands == [
        ["git", "checkout", "feature"],
        ["git", "branch", "-d", "feature-rebase"],
    ]
    for command in commands:
        subprocess.run(command, cwd=workspace, capture_output=True, check=False)
    assert _git("rev-parse", "feature-rebase", cwd=workspace) == late


def test_switching_branches_before_the_attempt_says_to_go_back_first(workspace):
    assert _check(workspace, "feature")[0].returncode == 0
    assert _step("create-temp-branch.sh", workspace).returncode == 0
    _git("checkout", "--quiet", "master", cwd=workspace)

    result = _step("attempt-rebase.sh", workspace)

    assert result.returncode == 1
    assert "Go back with 'git checkout feature'" in result.stderr
    assert "'git branch -d feature-rebase'" in result.stderr


def test_a_source_branch_checked_out_elsewhere_stops_the_apply(workspace):
    directory = _run_to_the_apply(workspace)
    second = workspace.parent / "second"
    _git("worktree", "add", "--quiet", str(second), "feature", cwd=workspace)

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 1
    assert f"'feature' is now checked out in '{second}'" in result.stderr
    way_back = (
        "first switch this checkout to another branch, "
        "or close the other worktree and run 'git checkout feature'."
    )
    assert way_back in result.stderr
    assert result.stderr.index(way_back) < result.stderr.index("git branch -D feature-rebase")
    _assert_warns_before_delete(result.stderr)


@pytest.mark.parametrize("change", ["deleted", "renamed"])
def test_a_source_branch_that_is_gone_stops_the_apply_with_the_way_back(workspace, change):
    directory = _run_to_the_apply(workspace)
    tip = _git("rev-parse", "feature", cwd=directory)
    arguments = ("-D", "feature") if change == "deleted" else ("-m", "feature", "renamed")
    _git("branch", *arguments, cwd=directory)

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 1
    assert "'feature' no longer exists, so the rebase was not applied" in result.stderr
    assert "git checkout <its new name>" in result.stderr
    assert f"git checkout -b feature {tip}" in result.stderr
    _assert_warns_before_delete(result.stderr)


def test_an_edit_made_while_a_conflicting_rebase_runs_is_not_aborted_away(workspace):
    (workspace / "keep.txt").write_text("keep")
    (workspace / "feature.txt").write_text("master's own")
    _git("add", ".", cwd=workspace)
    _git("commit", "--quiet", "-m", "chore: conflict", cwd=workspace)
    _git("push", "--quiet", "origin", "master", cwd=workspace)
    assert _check(workspace, "feature")[0].returncode == 0
    assert _step("create-temp-branch.sh", workspace).returncode == 0
    # The hook runs inside `git rebase`, which is where a caller's edit would fall.
    hook = workspace / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\necho edited >> keep.txt\n")
    hook.chmod(0o755)

    result = _step("attempt-rebase.sh", workspace)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "files without a conflict have changes" in result.stderr
    assert "\n  keep.txt\n" in result.stderr
    assert "\n  feature.txt\n" not in result.stderr
    assert "\n  git rebase --abort\n" in result.stderr
    assert (workspace / "keep.txt").read_text().startswith("keepedited")
    assert (workspace / ".git" / "rebase-merge").is_dir()


def test_the_apply_warns_that_aborting_a_rebase_discards_changes(workspace):
    directory = _run_to_the_apply(workspace)
    _start_operation(directory, "rebase")

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 1
    assert "a rebase is in progress" in result.stderr
    assert "Aborting a rebase discards uncommitted changes to tracked files" in result.stderr


def test_a_move_that_cannot_be_taken_back_says_where_the_branch_was_and_the_way_back(workspace):
    directory = _run_to_the_apply(workspace)
    tip = _git("rev-parse", "feature", cwd=directory)
    # The first move of a ref goes through, every later one is refused; the index lock
    # makes the switch between the two fail.
    hook = workspace / ".git" / "hooks" / "reference-transaction"
    hook.write_text(
        '#!/bin/sh\n[ "$1" = prepared ] || exit 0\n[ -e .git/moved ] && exit 1\ntouch .git/moved\n'
    )
    hook.chmod(0o755)
    (workspace / ".git" / "index.lock").write_text("")

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 1
    assert "the branch could not be moved back" in result.stderr
    assert f"Before the rebase it was at {tip}." in result.stderr
    assert (
        "Once the reason git gives is resolved, go back with 'git checkout feature'."
        in result.stderr
    )
    _assert_warns_before_delete(result.stderr)


def test_an_existing_copy_branch_is_not_simply_to_be_deleted(workspace):
    assert _check(workspace, "feature")[0].returncode == 0
    _git("branch", "feature-rebase", "master", cwd=workspace)

    result = _step("create-temp-branch.sh", workspace)

    assert result.returncode == 1
    assert "'feature-rebase' already exists, from an earlier run or your own." in result.stderr
    assert "rename it with 'git branch -m feature-rebase <new name>'" in result.stderr
    assert "Otherwise delete it with 'git branch -D feature-rebase'." in result.stderr


# --- A rebase that did not happen is a failure ------------------------------------------------
#
# `git rebase` fails for more than a conflict, an agent can give up, and a second run can start
# in the checkout of the first. None of these may end as a rebased and pushed branch.

_STATE = "artalized-rebase.state"
_WAY_BACK = [["git", "checkout", "feature"], ["git", "branch", "-d", "feature-rebase"]]


def _conflict_with_master(workspace: Path) -> None:
    """Give `origin/master` a commit that conflicts with the commit of `feature`."""
    (workspace / "feature.txt").write_text("master's own")
    _git("add", ".", cwd=workspace)
    _git("commit", "--quiet", "-m", "chore: conflict", cwd=workspace)
    _git("push", "--quiet", "origin", "master", cwd=workspace)


def _run_to_the_rebase(workspace: Path) -> None:
    """Run the two steps before the rebase itself."""
    assert _check(workspace, "feature")[0].returncode == 0
    assert _step("create-temp-branch.sh", workspace).returncode == 0


def _begin_rebase_onto_master(workspace: Path) -> None:
    """Start the rebase the way the agent does; it stops on the conflict."""
    subprocess.run(
        ["git", "rebase", "origin/master"], cwd=workspace, capture_output=True, check=False
    )


def _printed_commands(message: str) -> list[list[str]]:
    return [line.split() for line in message.splitlines() if line.startswith("  git ")]


def _without_an_identity(workspace: Path) -> dict[str, str | None]:
    """Take the committer identity away from `workspace`, whatever the machine has set up."""
    _git("config", "--unset", "user.name", cwd=workspace)
    _git("config", "--unset", "user.email", cwd=workspace)
    # Without this, git makes up an identity on a machine whose host name allows it.
    _git("config", "user.useConfigOnly", "true", cwd=workspace)
    return {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": None,
        "GIT_AUTHOR_EMAIL": None,
        "GIT_COMMITTER_NAME": None,
        "GIT_COMMITTER_EMAIL": None,
        "EMAIL": None,
    }


def _without_the_target(workspace: Path) -> dict[str, str | None]:
    _git("update-ref", "-d", "refs/remotes/origin/master", cwd=workspace)
    return {}


def _with_a_refusing_hook(workspace: Path) -> dict[str, str | None]:
    hook = workspace / ".git" / "hooks" / "pre-rebase"
    hook.write_text("#!/bin/sh\necho 'the hook says no' >&2\nexit 1\n")
    hook.chmod(0o755)
    return {}


def _with_a_held_lock(workspace: Path) -> dict[str, str | None]:
    (workspace / ".git" / "index.lock").write_text("")
    return {}


_FAILURES = {
    "no committer identity": (_without_an_identity, "auto-detection is disabled"),
    "no target branch": (_without_the_target, "invalid upstream 'origin/master'"),
    "a hook that refuses": (_with_a_refusing_hook, "the hook says no"),
    "a held lock": (_with_a_held_lock, "index.lock': File exists"),
}


@pytest.mark.parametrize("failure", _FAILURES)
def test_a_rebase_that_fails_without_a_conflict_is_not_handed_to_the_agent(workspace, failure):
    _advance_master(workspace)
    _run_to_the_rebase(workspace)
    feature = _git("rev-parse", "feature", cwd=workspace)
    arrange, said_by_git = _FAILURES[failure]
    changes = arrange(workspace)

    result = _step("attempt-rebase.sh", workspace, changes=changes)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "git rebase failed, and not on a conflict" in result.stderr
    assert "not handed to the agent" in result.stderr
    assert "Git said:\n" in result.stderr
    assert said_by_git in result.stderr
    assert "Your files and 'feature' are unchanged." in result.stderr
    assert _printed_commands(result.stderr) == _WAY_BACK
    assert "Resolve what git reports before you run rebase again." in result.stderr
    assert not (workspace / ".git" / "rebase-merge").exists()
    assert _git("rev-parse", "feature", "feature-rebase", cwd=workspace).split() == [feature] * 2


def test_a_conflict_is_still_handed_to_the_agent(workspace):
    _conflict_with_master(workspace)
    _run_to_the_rebase(workspace)

    result = _step("attempt-rebase.sh", workspace)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"status": "conflicts"}
    assert not (workspace / ".git" / "rebase-merge").exists()
    assert _git("status", "--porcelain", cwd=workspace) == ""


def _record_a_resolution(workspace: Path) -> None:
    """Resolve the conflict of `feature` once, so that git remembers how, and take the rebase
    back."""
    feature = _git("rev-parse", "feature", cwd=workspace)
    _git("checkout", "--quiet", "feature", cwd=workspace)
    _begin_rebase_onto_master(workspace)
    (workspace / "feature.txt").write_text("both")
    _git("add", "feature.txt", cwd=workspace)
    _git("-c", "core.editor=true", "rebase", "--continue", cwd=workspace)
    _git("reset", "--quiet", "--hard", feature, cwd=workspace)
    _git("checkout", "--quiet", "master", cwd=workspace)


def test_a_conflict_that_git_remembers_how_to_resolve_is_still_a_conflict(workspace):
    _git("config", "rerere.enabled", "true", cwd=workspace)
    _git("config", "rerere.autoUpdate", "true", cwd=workspace)
    _conflict_with_master(workspace)
    _record_a_resolution(workspace)
    _run_to_the_rebase(workspace)

    result = _step("attempt-rebase.sh", workspace)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"status": "conflicts"}
    assert not (workspace / ".git" / "rebase-merge").exists()
    assert _git("status", "--porcelain", cwd=workspace) == ""


def test_a_failed_rebase_that_cannot_be_aborted_says_how_to_close_it(workspace):
    _advance_master(workspace)
    _run_to_the_rebase(workspace)
    # The hook runs inside `git rebase` and holds the index from then on: the rebase stops
    # without a conflict, and the abort of the step fails as well.
    hook = workspace / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\ntouch .git/index.lock\n")
    hook.chmod(0o755)

    result = _step("attempt-rebase.sh", workspace)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "git rebase failed, and not on a conflict" in result.stderr
    assert "is still open, because git could not abort it" in result.stderr
    assert "left half made (as on a full disk), 'git rebase --quit' removes it." in result.stderr
    assert _printed_commands(result.stderr) == [["git", "rebase", "--abort"], *_WAY_BACK]
    assert (workspace / ".git" / "rebase-merge").is_dir()


@pytest.mark.parametrize("left_as", ["aborted", "a commit on the old base"])
def test_a_rebase_that_was_given_up_is_not_applied(workspace, left_as):
    _conflict_with_master(workspace)
    _run_to_the_rebase(workspace)
    assert json.loads(_step("attempt-rebase.sh", workspace).stdout) == {"status": "conflicts"}
    # What the agent does when it cannot resolve the conflict.
    _begin_rebase_onto_master(workspace)
    _git("rebase", "--abort", cwd=workspace)
    if left_as == "a commit on the old base":
        (workspace / "note.txt").write_text("note")
        _git("add", ".", cwd=workspace)
        _git("commit", "--quiet", "-m", "chore: note", cwd=workspace)
    feature = _git("rev-parse", "feature", cwd=workspace)
    target = _git("rev-parse", "origin/master", cwd=workspace)

    result = _step("apply-to-working.sh", workspace)

    assert result.returncode == 1
    assert result.stdout == ""
    not_rebased = (
        f"'feature' was not rebased: 'feature-rebase' is not on top of 'origin/master' ({target})."
    )
    assert not_rebased in result.stderr
    assert "Nothing was applied and nothing is pushed." in result.stderr
    assert ("the rebase was given up" in result.stderr) == (left_as == "aborted")
    assert "Your files and 'feature' are unchanged." in result.stderr
    # `-d` refuses a copy with commits of its own, so that way back deletes it with `-D`.
    delete = "-d" if left_as == "aborted" else "-D"
    way_back = f"'git checkout feature' and 'git branch {delete} feature-rebase'."
    assert way_back in result.stderr
    warning = "Commits you made on 'feature-rebase' are deleted with it"
    assert (warning in result.stderr) == (left_as != "aborted")
    assert _git("rev-parse", "feature", cwd=workspace) == feature
    assert _git("branch", "--show-current", cwd=workspace) == "feature-rebase"
    assert (workspace / ".git" / _STATE).exists()
    for command in re.findall(r"'(git [^']+)'", way_back):
        subprocess.run(shlex.split(command), cwd=workspace, capture_output=True, check=True)
    next_run = _check(workspace, "feature", run="run-2")[0]
    assert next_run.returncode == 0, next_run.stderr


def test_a_branch_that_was_already_on_its_target_is_applied_and_says_so(workspace):
    _run_to_the_rebase(workspace)
    feature = _git("rev-parse", "feature", cwd=workspace)
    assert json.loads(_step("attempt-rebase.sh", workspace).stdout) == {"status": "clean"}

    result = _step("apply-to-working.sh", workspace)

    assert result.returncode == 0, result.stderr
    assert "'feature' was already on top of 'origin/master', so no commit changed." in result.stdout
    assert "Applied rebased state" not in result.stdout
    assert _git("rev-parse", "feature", cwd=workspace) == feature
    assert _git("branch", "--show-current", cwd=workspace) == "feature"


def test_a_target_that_got_commits_during_the_run_does_not_stop_the_apply(workspace):
    directory = _run_to_the_apply(workspace)
    _git("fetch", "--quiet", "origin", cwd=directory)
    elsewhere = workspace.parent / "elsewhere"
    _git("clone", "--quiet", str(workspace.parent / "remote.git"), str(elsewhere), cwd=workspace)
    (elsewhere / "later.txt").write_text("later")
    _git("add", ".", cwd=elsewhere)
    _git("commit", "--quiet", "-m", "chore: later", cwd=elsewhere)
    _git("push", "--quiet", "origin", "master", cwd=elsewhere)
    _git("fetch", "--quiet", "origin", cwd=directory)

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 0, result.stderr
    assert "Applied rebased state to 'feature'" in result.stdout


def test_a_target_that_was_rewritten_during_the_run_is_named_as_the_possible_reason(workspace):
    _advance_master(workspace)
    _run_to_the_rebase(workspace)
    elsewhere = workspace.parent / "elsewhere"
    _git("clone", "--quiet", str(workspace.parent / "remote.git"), str(elsewhere), cwd=workspace)
    _git("commit", "--quiet", "--amend", "-m", "chore: rewritten", cwd=elsewhere)
    _git("push", "--quiet", "--force", "origin", "master", cwd=elsewhere)
    _git("fetch", "--quiet", "origin", cwd=workspace)
    assert json.loads(_step("attempt-rebase.sh", workspace).stdout) == {"status": "clean"}

    result = _step("apply-to-working.sh", workspace)

    assert result.returncode == 1
    rewritten = (
        "'origin/master' no longer contains that commit: it was rewritten while the run worked, "
        "so a rebase onto the new target fails this check too."
    )
    assert rewritten in result.stderr


def _everything(workspace: Path) -> str:
    """Every ref, what is checked out and the record of the run."""
    return "\n".join(
        [
            _git("for-each-ref", cwd=workspace),
            _git("status", "--porcelain", "--branch", cwd=workspace),
            (workspace / ".git" / _STATE).read_text(),
        ]
    )


@pytest.mark.parametrize("first_run_is", ["between two steps", "resolving a conflict"])
def test_a_second_run_stops_in_its_first_step_with_nothing_changed(workspace, first_run_is):
    _git("branch", "other", "feature", cwd=workspace)
    _conflict_with_master(workspace)
    _run_to_the_rebase(workspace)
    if first_run_is == "resolving a conflict":
        _begin_rebase_onto_master(workspace)
    before = _everything(workspace)

    result, outputs = _check(workspace, "other", run="run-2")

    assert result.returncode == 1
    assert not outputs
    in_progress = (
        f"another rebase run, of 'feature', is at work in '{workspace}', or stopped there "
        "before it finished: its branch 'feature-rebase' exists. Nothing was changed."
    )
    assert in_progress in result.stderr
    assert "If that run is still working, wait for it to end." in result.stderr
    assert "go back with 'git checkout feature'" in result.stderr
    assert "rename it with 'git branch -m feature-rebase <new name>'" in result.stderr
    assert "otherwise delete it with 'git branch -D feature-rebase'" in result.stderr
    assert ("A rebase is in progress there." in result.stderr) == (
        first_run_is == "resolving a conflict"
    )
    assert "Finish or abort it, then run rebase again." not in result.stderr
    assert _everything(workspace) == before


def test_the_first_run_completes_after_a_second_run_was_refused(workspace):
    _git("branch", "other", "feature", cwd=workspace)
    directory = _run_to_the_apply(workspace)
    assert _check(workspace, "other", run="run-2")[0].returncode == 1

    result = _step("apply-to-working.sh", directory)

    assert result.returncode == 0, result.stderr
    assert _git("branch", "--show-current", cwd=workspace) == "feature"
    _git("merge-base", "--is-ancestor", "origin/master", "feature", cwd=workspace)
    assert _git("rev-parse", "other", cwd=workspace) != _git("rev-parse", "feature", cwd=workspace)
    assert _check(workspace, "other", run="run-2")[0].returncode == 0


def test_a_second_run_of_a_branch_open_in_a_worktree_stops_in_its_first_step(workspace):
    worktree = workspace / ".worktrees" / "feature"
    _git("worktree", "add", "--quiet", str(worktree), "feature", cwd=workspace)
    _advance_master(workspace)
    assert _check(workspace, "feature", run="run-1")[0].returncode == 0
    assert _step("create-temp-branch.sh", worktree).returncode == 0
    refs = _git("for-each-ref", cwd=workspace)

    # The first run's worktree has the copy checked out, so `feature` is open nowhere.
    result, outputs = _check(workspace, "feature", run="run-2")

    assert result.returncode == 1
    assert not outputs
    taken = (
        f"branch 'feature-rebase' already exists and is checked out in '{worktree}'. "
        "Another rebase run may be at work there. Nothing was changed."
    )
    assert taken in result.stderr
    assert "If a run is still working there, wait for it to end." in result.stderr
    assert f"""'git -C "{worktree}" checkout feature'""" in result.stderr
    assert "rename it with 'git branch -m feature-rebase <new name>'" in result.stderr
    assert "Otherwise delete it with 'git branch -D feature-rebase'." in result.stderr
    assert _git("branch", "--show-current", cwd=workspace) == "master"
    assert _git("for-each-ref", cwd=workspace) == refs
    assert not (workspace / ".git" / _STATE).exists()

    for script in ("attempt-rebase.sh", "apply-to-working.sh"):
        step = _step(script, worktree)
        assert step.returncode == 0, step.stderr
    _git("merge-base", "--is-ancestor", "origin/master", "feature", cwd=workspace)


def test_a_copy_that_is_checked_out_nowhere_stops_the_first_step(workspace):
    _git("branch", "feature-rebase", "master", cwd=workspace)

    result, outputs = _check(workspace, "feature")

    assert result.returncode == 1
    assert not outputs
    taken = (
        "branch 'feature-rebase' already exists, from an earlier run or your own. "
        "Another rebase run may be at work with it. Nothing was changed."
    )
    assert taken in result.stderr
    assert "Otherwise delete it with 'git branch -D feature-rebase'." in result.stderr
    assert _git("branch", "--show-current", cwd=workspace) == "master"


def test_a_run_that_started_before_the_first_made_its_copy_stops_the_first(workspace):
    _git("branch", "other", "feature", cwd=workspace)
    _advance_master(workspace)
    assert _check(workspace, "feature", run="run-1")[0].returncode == 0
    assert _check(workspace, "other", run="run-2")[0].returncode == 0
    before = _everything(workspace)

    result = _step("create-temp-branch.sh", workspace, run="run-1")

    assert result.returncode == 1
    assert result.stdout == ""
    took_over = (
        f"another rebase run, of 'other', started in '{workspace}' after this run, "
        "so this run stopped and changed nothing more."
    )
    assert took_over in result.stderr
    assert "Wait for that run to end, then run rebase again." in result.stderr
    assert _everything(workspace) == before
    assert _step("create-temp-branch.sh", workspace, run="run-2").returncode == 0
    assert _git("branch", "--show-current", cwd=workspace) == "other-rebase"


@pytest.mark.parametrize(
    "script", ["create-temp-branch.sh", "attempt-rebase.sh", "apply-to-working.sh"]
)
def test_a_step_does_not_act_on_the_record_of_another_run(workspace, script):
    _advance_master(workspace)
    assert _check(workspace, "feature")[0].returncode == 0
    for earlier in ("create-temp-branch.sh", "attempt-rebase.sh", "apply-to-working.sh"):
        if earlier == script:
            break
        assert _step(earlier, workspace).returncode == 0
    before = _everything(workspace)

    result = _step(script, workspace, run="run-2")

    assert result.returncode == 1
    assert result.stdout == ""
    assert "another rebase run, of 'feature', started in" in result.stderr
    assert _everything(workspace) == before


def test_the_record_of_a_stopped_run_does_not_block_once_its_copy_is_gone(workspace):
    _run_to_the_rebase(workspace)
    for command in _WAY_BACK:
        subprocess.run(command, cwd=workspace, capture_output=True, check=True)
    assert "run-1" in (workspace / ".git" / _STATE).read_text()

    result, outputs = _check(workspace, "feature", run="run-2")

    assert result.returncode == 0, result.stderr
    assert outputs["source_branch"] == "feature"
    assert "REBASE_RUN_ID=run-2\n" in (workspace / ".git" / _STATE).read_text()


def test_a_run_that_continues_a_failed_run_finds_its_record(workspace):
    directory = _run_to_the_apply(workspace)

    result = _step(
        "apply-to-working.sh",
        directory,
        run="run-2",
        changes={"ARTALIZED_RETRY_BUDGET_RUN_ID": "run-1"},
    )

    assert result.returncode == 0, result.stderr
    assert _git("branch", "--show-current", cwd=directory) == "feature"


@pytest.mark.parametrize("record", ["foo $bar\n", "exit 3\n"])
def test_a_file_that_is_no_record_of_a_run_does_not_stop_the_first_step(workspace, record):
    (workspace / ".git" / _STATE).write_text(record)

    result, outputs = _check(workspace, "feature")

    assert result.returncode == 0, result.stderr
    assert outputs["source_branch"] == "feature"


@pytest.mark.parametrize("locale", ["C", "C.UTF-8"])
def test_the_record_of_another_run_is_read_without_running_it(workspace, monkeypatch, locale):
    monkeypatch.setenv("LC_ALL", locale)
    branch = "fix/it's-$x;(y)-\u00e9"
    _git("branch", branch, "feature", cwd=workspace)
    assert _check(workspace, branch, run="run-1")[0].returncode == 0
    assert _step("create-temp-branch.sh", workspace).returncode == 0
    with (workspace / ".git" / _STATE).open("a") as record:
        record.write("exit 3\n")

    result = _check(workspace, "feature", run="run-2")[0]

    assert result.returncode == 1
    assert f"another rebase run, of '{branch}', is at work" in result.stderr
    assert f"its branch '{branch}-rebase' exists." in result.stderr


@pytest.mark.parametrize("missing_from", ["the step", "the record"])
def test_a_step_without_a_run_id_to_compare_says_which_one_is_missing(workspace, missing_from):
    assert _check(workspace, "feature")[0].returncode == 0
    changes = {}
    if missing_from == "the step":
        changes = {"ARTALIZED_RUN_ID": None, "ARTALIZED_RETRY_BUDGET_RUN_ID": None}
        message = "the engine provided no run id to this step"
    else:
        state = workspace / ".git" / _STATE
        state.write_text(state.read_text().replace("REBASE_RUN_ID=run-1\n", ""))
        message = f"the record of the run in '{workspace}' names no run id"

    result = _step("create-temp-branch.sh", workspace, changes=changes)

    assert result.returncode == 1
    assert result.stdout == ""
    assert message in result.stderr
    assert "changed nothing more." in result.stderr
    assert "another rebase run" not in result.stderr
    assert _git("branch", "--list", "feature-rebase", cwd=workspace) == ""


def test_without_a_run_id_the_first_step_stops_before_anything_changes(workspace):
    result, outputs = _check(workspace, "feature", run="")

    assert result.returncode == 1
    assert "the engine provided no run id" in result.stderr
    assert not outputs
    assert _git("branch", "--show-current", cwd=workspace) == "master"
    assert not (workspace / ".git" / _STATE).exists()
