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


def _check(workspace: Path, source: str) -> tuple[subprocess.CompletedProcess, dict]:
    output_file = workspace.parent / "outputs.json"
    result = subprocess.run(
        [str(_CHECK)],
        cwd=workspace,
        input=json.dumps({"source_branch": source, "target_branch": "master"}),
        env={**os.environ, "ARTALIZED_OUTPUT_FILE": str(output_file)},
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


def _step(script: str, directory: Path) -> subprocess.CompletedProcess:
    """Run one of the steps that follow the precondition check, in `directory`."""
    environment = {
        **os.environ,
        "ARTALIZED_INPUT_directory": str(directory),
        "ARTALIZED_INPUT_target_branch": "master",
    }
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
