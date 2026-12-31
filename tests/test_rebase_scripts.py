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
"""Tests of the rebase precondition check: which checkout the rebase runs in, and refusals."""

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
