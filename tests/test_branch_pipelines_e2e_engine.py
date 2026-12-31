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
"""Engine runs of ``land`` and ``update`` with a scripted AI review.

The review is the only node that is scripted. The dry run, the gate, the question and the write
run for real, in the engine's sandbox, on a branch that is open in a worktree.
"""

import json
import subprocess
from pathlib import Path

import fixture_repository
import pytest

pytest.importorskip("artalized_pipeline")

from artalized_pipeline.deploy import deploy_pack
from artalized_pipeline.runner import ScriptedFixture

TASK = "task/clean-widget"
MILESTONE = "milestone/v2-auth"


def _git(directory: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=directory, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def run_pipeline(e2e_harness, platform_root):
    """Run a branch pipeline on a task whose branch is open in a worktree."""
    workspace = e2e_harness.workspace_root
    fixture_repository.build(workspace)
    fixture_repository.add_clean_task(workspace, TASK)
    (workspace / ".git" / "info" / "exclude").write_text(".worktrees/\n")
    _git(workspace, "checkout", "--quiet", "master")
    _git(workspace, "worktree", "add", "--quiet", ".worktrees/task", TASK)
    deploy_pack(platform_root, "git-ops", workspace)
    pack = workspace / ".artalized" / "packs-fetched" / "git-ops"

    def run(pipeline: str, confidence: str, answers: list[str] | None = None, **inputs: str):
        e2e_harness.write_binding(
            pipeline, resolve={"branch-review": "branch-review"}, profile="scripted"
        )
        review = {"confidence": confidence, "summary": "scripted"}
        return e2e_harness.run(
            pipeline,
            pack / "pipelines" / f"{pipeline}.yaml",
            scripted_fixture=ScriptedFixture(agent_outputs={"review": json.dumps(review)}),
            hitl_answers=answers,
            initial_inputs={"branch_id": TASK, **inputs},
        )

    return workspace, run


def test_a_confident_review_updates_the_branch_in_its_worktree(run_pipeline):
    workspace, run = run_pipeline

    result = run("update", "0.95")

    result.assert_complete()
    result.assert_node_completed("integrate_autonomous")
    assert not result.instance_rows("escalate")
    worktree = workspace / ".worktrees" / "task"
    assert _git(worktree, "branch", "--show-current") == TASK
    assert not _git(worktree, "status", "--porcelain")
    _git(worktree, "merge-base", "--is-ancestor", MILESTONE, "HEAD")
    assert _git(workspace, "branch", "--show-current") == "master"


def test_the_review_receives_the_diff(run_pipeline):
    workspace, run = run_pipeline

    result = run("land", "0.95")

    result.assert_complete()
    review = result.instance_rows("review")[0]["node_id"]
    received = result.store.get_variable(result.run_id, f"nodes.{review}.input", "changes")
    assert "+Widget states" in received
    assert "No test suite is configured" in received


def test_an_unsure_review_lands_the_branch_only_after_approval(run_pipeline):
    workspace, run = run_pipeline
    before = _git(workspace, "rev-parse", MILESTONE)

    result = run("land", "0.2", answers=["proceed"])

    result.assert_complete()
    result.assert_node_completed("escalate")
    result.assert_node_completed("integrate_supervised")
    assert _git(workspace, "rev-parse", f"{MILESTONE}^") == before
    assert not _git(workspace, "diff", TASK, MILESTONE, "--", "widget.txt")


def test_the_caller_can_do_without_approval(run_pipeline):
    _, run = run_pipeline

    result = run("land", "0.2", approval="never")

    result.assert_complete()
    assert not result.instance_rows("escalate")


def test_a_clean_up_deletes_a_landed_branch(e2e_harness, platform_root):
    workspace = e2e_harness.workspace_root
    fixture_repository.build(workspace)
    fixture_repository.add_clean_task(workspace, TASK)
    _git(workspace, "checkout", "--quiet", MILESTONE)
    _git(workspace, "merge", "--squash", TASK)
    _git(workspace, "commit", "--quiet", "--message", "Land the task")
    deploy_pack(platform_root, "git-ops", workspace)
    pipeline = workspace / ".artalized/packs-fetched/git-ops/pipelines/clean-up.yaml"

    result = e2e_harness.run("clean-up", pipeline, initial_inputs={"branches": TASK})

    result.assert_complete()
    assert TASK not in _git(workspace, "branch", "--format=%(refname:short)").splitlines()
