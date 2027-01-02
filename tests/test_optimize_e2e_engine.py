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

"""Full engine-runtime e2e for the shipped ``optimize`` pipeline.

Drives the real ``optimize`` pack start-to-complete through the headless
e2e harness — no server, no monkeypatching. The shipped pipeline YAML, node
scripts, contracts, and a ``scripted`` binding are installed into a throwaway
git workspace, then the pipeline is run with:

- scripted HITL answers for the source/target/mode (and approval) prompts,
- a scripted agent plan for ``agent_analyze_plan`` (the two-group ``_PLAN``).

``route_approval`` is a deterministic script node (not an agent_router node): it reads
``optimize_approval_required`` from ``.artalized/config.json`` and routes in
code, so no scripted route is needed — the route follows the config the test
writes.

Both approval routes are covered:

- ``auto`` — with ``optimize_approval_required=false`` the script routes to the
  ``auto`` branch, which is referenced ONLY by ``merge_approval.converge``. This
  exercises the converge branch-key activation fix and the script-stdin-drain
  fix end-to-end.
- ``approval-needed`` — with ``optimize_approval_required=true`` the script
  routes to ``approval-needed``, the ``hitl_approval`` gate is answered ``yes``,
  and the merge converges from the HITL branch.

Each route asserts the run reaches ``complete``, the tree hash is preserved
(pre == post), history is rewritten into the two expected conventional commits,
and the ``<source>-optimize`` side branch is created then cleaned up.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

pytest.importorskip("artalized_pipeline")

from artalized_pipeline.deploy import deploy_pack
from artalized_pipeline.runner import ScriptedFixture

# Root of the Artalized repository — two levels above pipeline/tests/.

# Fixed optimization plan produced by the scripted agent substitute: four source
# commits across two logical concerns (auth, db) grouped into two semantic
# conventional commits. Mirrors packs/git-ops/tests/test_optimize_e2e.py.
_PLAN = json.dumps(
    {
        "mode": "default",
        "groups": [
            {
                "message": "feat(auth): add login form with validation",
                "files": ["ui.py", "auth.py", "auth_helper.py"],
            },
            {
                "message": "feat(db): add database schema with migrations",
                "files": ["db.py", "db_migration.py"],
            },
        ],
    }
)



def _platform_root() -> Path:
    """The scratch platform root conftest points the engine at (its `packs/` holds this pack)."""
    return Path(os.environ["ARTALIZED_PACK_SOURCE"]).parent


def _run(cmd, cwd, env):
    """Run a command, asserting a zero exit and returning the completed process."""
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, (
        f"command {cmd!r} failed (rc={result.returncode}):\n"
        f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    return result


def _git(args, cwd, env):
    return _run(["git"] + args, cwd=cwd, env=env)


def _seed_git_repo(workspace: Path) -> tuple[str, dict]:
    """Seed the harness workspace as a git repo with a bare remote.

    The workspace root doubles as the git working tree (the shipped scripts run
    ``git`` in the engine's cwd, which is the workspace root). The ``.artalized``
    tree, the pipeline YAML, the state DB, and the remote are excluded from git
    so ``check-preconditions.sh``'s clean-tree check passes.

    Commit layout on ``feature-e2e`` (four non-conventional commits):
      1. add auth login form    — ui.py
      2. add database schema    — db.py
      3. fix login validation   — auth.py, auth_helper.py
      4. add migration scripts  — db_migration.py

    Returns ``(feature_branch, env)``.
    """
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Test User",
            "GIT_AUTHOR_EMAIL": "test@test.com",
            "GIT_COMMITTER_NAME": "Test User",
            "GIT_COMMITTER_EMAIL": "test@test.com",
        }
    )

    remote = workspace.parent / "remote.git"
    remote.mkdir(parents=True, exist_ok=True)
    _git(["init", "--bare", str(remote)], cwd=workspace.parent, env=env)

    _git(["init", str(workspace)], cwd=workspace.parent, env=env)
    _git(["config", "user.email", "test@test.com"], cwd=workspace, env=env)
    _git(["config", "user.name", "Test User"], cwd=workspace, env=env)
    _git(["remote", "add", "origin", str(remote)], cwd=workspace, env=env)

    # Keep harness scaffolding out of the working tree so the clean-tree
    # precondition holds.
    exclude = workspace / ".git" / "info" / "exclude"
    exclude.write_text(".artalized/\nstate.db*\n*.yaml\nremote.git/\n")

    (workspace / "readme.txt").write_text("initial")
    _git(["add", "readme.txt"], cwd=workspace, env=env)
    _git(["commit", "-m", "chore: initial commit"], cwd=workspace, env=env)
    _git(["push", "-u", "origin", "master"], cwd=workspace, env=env)

    feature = "feature-e2e"
    _git(["checkout", "-b", feature], cwd=workspace, env=env)

    (workspace / "ui.py").write_text("def login_form(): pass")
    _git(["add", "ui.py"], cwd=workspace, env=env)
    _git(["commit", "-m", "add auth login form"], cwd=workspace, env=env)

    (workspace / "db.py").write_text("def create_schema(): pass")
    _git(["add", "db.py"], cwd=workspace, env=env)
    _git(["commit", "-m", "add database schema"], cwd=workspace, env=env)

    (workspace / "auth.py").write_text("def validate(): pass")
    (workspace / "auth_helper.py").write_text("def helper(): pass")
    _git(["add", "auth.py", "auth_helper.py"], cwd=workspace, env=env)
    _git(["commit", "-m", "fix login validation"], cwd=workspace, env=env)

    (workspace / "db_migration.py").write_text("def migrate(): pass")
    _git(["add", "db_migration.py"], cwd=workspace, env=env)
    _git(["commit", "-m", "add migration scripts"], cwd=workspace, env=env)

    _git(["push", "-u", "origin", feature], cwd=workspace, env=env)

    return feature, env


def _install_optimize(e2e_harness, approval_required: bool) -> Path:
    """Deploy the shipped optimize pack into the harness workspace.

    Installs the real pipeline YAML, node scripts, and contracts via
    ``deploy_pack`` (mirroring test_git_ops_pipelines.py), writes a
    ``scripted`` binding so the run is driven by the in-process scripted
    fixture, and writes ``.artalized/config.json`` toggling approval gating.
    The ``route_approval`` script node reads that config in code, so the route
    it selects follows ``approval_required`` deterministically.

    Returns the deployed pipeline YAML path.
    """
    workspace = e2e_harness.workspace_root
    deploy_pack(_platform_root(), "git-ops", workspace)

    # Scripted binding: drive the one agent contract through the in-process
    # scripted ai_tool instead of the shipped ``claude`` default. The approval
    # routing is a plain script node — no contract, no binding entry.
    e2e_harness.write_binding(
        "optimize",
        resolve={
            "optimize": "optimize",
        },
        profile="scripted",
    )

    config = {"optimize_approval_required": approval_required}
    (workspace / ".artalized" / "config.json").write_text(json.dumps(config))

    return (
        workspace / ".artalized" / "packs-fetched" / "git-ops" / "pipelines" / "optimize.yaml"
    )


def _assert_optimized(workspace: Path, feature: str, env: dict, pre_tree: str) -> None:
    """Assert the repo was optimized into the two expected conventional commits."""
    post_tree = _git(["rev-parse", "HEAD^{tree}"], cwd=workspace, env=env).stdout.strip()
    assert pre_tree == post_tree, f"tree hash mismatch: pre={pre_tree!r} post={post_tree!r}"

    subjects = (
        _git(["log", "origin/master..HEAD", "--format=%s"], cwd=workspace, env=env)
        .stdout.strip()
        .splitlines()
    )
    assert subjects == [
        "feat(db): add database schema with migrations",
        "feat(auth): add login form with validation",
    ], f"unexpected optimized history: {subjects}"

    # Side branch created during the run, then cleaned up.
    assert not _git(
        ["branch", "--list", f"{feature}-optimize"], cwd=workspace, env=env
    ).stdout.strip(), "side branch was not cleaned up"
    assert not (workspace / ".git" / "optimize.state").exists(), (
        "state file not removed by cleanup-side-branch.sh"
    )


class TestGitOptimizeEngineRuntimeE2E:
    """The shipped optimize pipeline runs to completion under the engine."""

    def test_auto_route_runs_to_completion(self, e2e_harness):
        """Auto route: config approval=false -> script routes 'auto', merge converges."""
        feature, env = _seed_git_repo(e2e_harness.workspace_root)
        pipeline_path = _install_optimize(e2e_harness, approval_required=False)

        pre_tree = _git(
            ["rev-parse", "HEAD^{tree}"], cwd=e2e_harness.workspace_root, env=env
        ).stdout.strip()

        result = e2e_harness.run(
            "optimize",
            pipeline_path,
            scripted_fixture=ScriptedFixture(
                agent_outputs={"agent_analyze_plan": _PLAN},
            ),
            # source/target/mode are external trigger inputs, not interactive prompts.
            # The approval gate is skipped on the auto route, so no HITL answers are
            # needed.
            initial_inputs={
                "source_branch": feature,
                "target_branch": "",
                "mode": "default",
            },
        )

        result.assert_complete()
        result.assert_node_output("route_approval", "auto")
        result.assert_node_completed("merge_approval")
        result.assert_node_completed("apply_to_working")
        result.assert_node_completed("cleanup_side_branch")
        result.assert_node_completed("summarize")
        # The approval gate did not run on the auto route.
        assert not result.instance_rows("hitl_approval")
        _assert_optimized(e2e_harness.workspace_root, feature, env, pre_tree)

    def test_approval_route_runs_to_completion(self, e2e_harness):
        """Approval route: config approval=true -> script routes 'approval-needed', HITL 'yes'."""
        feature, env = _seed_git_repo(e2e_harness.workspace_root)
        pipeline_path = _install_optimize(e2e_harness, approval_required=True)

        pre_tree = _git(
            ["rev-parse", "HEAD^{tree}"], cwd=e2e_harness.workspace_root, env=env
        ).stdout.strip()

        result = e2e_harness.run(
            "optimize",
            pipeline_path,
            scripted_fixture=ScriptedFixture(
                agent_outputs={"agent_analyze_plan": _PLAN},
            ),
            # source/target/mode are external trigger inputs; only the approval
            # gate remains interactive on this route — answer it 'yes'.
            initial_inputs={
                "source_branch": feature,
                "target_branch": "",
                "mode": "default",
            },
            hitl_answers=["yes"],
        )

        result.assert_complete()
        result.assert_node_output("route_approval", "approval-needed")
        result.assert_node_completed("hitl_approval")
        result.assert_node_completed("merge_approval")
        result.assert_node_completed("apply_to_working")
        result.assert_node_completed("cleanup_side_branch")
        result.assert_node_completed("summarize")
        _assert_optimized(e2e_harness.workspace_root, feature, env, pre_tree)

    def test_approval_route_rejection_does_not_apply(self, e2e_harness):
        """Answering the approval gate 'no' must NOT apply the rewrite.

        The run ends as a clean not-applied no-op: apply_to_working never runs,
        the source branch is left untouched, and the scratch is cleaned up.
        """
        feature, env = _seed_git_repo(e2e_harness.workspace_root)
        pipeline_path = _install_optimize(e2e_harness, approval_required=True)

        source_before = _git(
            ["rev-parse", feature], cwd=e2e_harness.workspace_root, env=env
        ).stdout.strip()

        result = e2e_harness.run(
            "optimize",
            pipeline_path,
            scripted_fixture=ScriptedFixture(
                agent_outputs={"agent_analyze_plan": _PLAN},
            ),
            initial_inputs={
                "source_branch": feature,
                "target_branch": "",
                "mode": "default",
            },
            hitl_answers=["no"],
        )

        result.assert_complete()
        result.assert_node_completed("hitl_approval")
        # hitl_approval routed to its `rejected` channel (not `approved`).
        result.assert_node_output("hitl_approval", "rejected")
        # The reject path cleaned up; apply/merge never ran.
        result.assert_node_completed("reject_cleanup")
        # The summary node is on the applied path only — never on reject.
        assert not result.instance_rows("summarize"), "summarize must not run on the rejected path"
        assert not any(
            r["status"] == "complete" for r in result.instance_rows("apply_to_working")
        ), "apply_to_working must NOT run when approval was rejected"
        assert not any(r["status"] == "complete" for r in result.instance_rows("merge_approval")), (
            "merge_approval must NOT converge on a rejected answer"
        )

        # The source branch is unchanged — the optimization was not applied.
        source_after = _git(
            ["rev-parse", feature], cwd=e2e_harness.workspace_root, env=env
        ).stdout.strip()
        assert source_after == source_before, (
            "source branch must be untouched when approval is rejected"
        )
        # Scratch artifacts were discarded.
        assert not _git(
            ["branch", "--list", f"{feature}-optimize"],
            cwd=e2e_harness.workspace_root,
            env=env,
        ).stdout.strip(), "scratch branch must be cleaned up on rejection"

    def test_uncommitted_changes_survive_the_run(self, e2e_harness):
        """The run rewrites the checked-out branch and leaves what is not committed as it was."""
        workspace = e2e_harness.workspace_root
        feature, env = _seed_git_repo(workspace)
        pipeline_path = _install_optimize(e2e_harness, approval_required=False)
        (workspace / "ui.py").write_text("def login_form(): return 'not staged'\n")
        (workspace / "db.py").write_text("def create_schema(): return 'staged'\n")
        _git(["add", "db.py"], cwd=workspace, env=env)
        not_staged = _git(["diff"], cwd=workspace, env=env).stdout
        staged = _git(["diff", "--cached"], cwd=workspace, env=env).stdout
        assert not_staged and staged
        pre_tree = _git(["rev-parse", "HEAD^{tree}"], cwd=workspace, env=env).stdout.strip()

        result = e2e_harness.run(
            "optimize",
            pipeline_path,
            scripted_fixture=ScriptedFixture(agent_outputs={"agent_analyze_plan": _PLAN}),
            initial_inputs={"source_branch": feature, "target_branch": "", "mode": "default"},
        )

        result.assert_complete()
        assert _git(["diff"], cwd=workspace, env=env).stdout == not_staged
        assert _git(["diff", "--cached"], cwd=workspace, env=env).stdout == staged
        _assert_optimized(workspace, feature, env, pre_tree)

    def test_plan_is_read_from_the_recorded_output_not_the_closing_message(self, e2e_harness):
        """The agent is told its input and hands over its plan as a typed output.

        A real model records `groups` and ends with a sentence, so a pipeline that
        reads the plan from that sentence finds none.
        """
        feature, _env = _seed_git_repo(e2e_harness.workspace_root)
        pipeline_path = _install_optimize(e2e_harness, approval_required=False)

        result = e2e_harness.run(
            "optimize",
            pipeline_path,
            scripted_fixture=ScriptedFixture(agent_outputs={"agent_analyze_plan": _PLAN}),
            initial_inputs={"source_branch": feature, "target_branch": "", "mode": "2-pass"},
        )

        result.assert_complete()
        context = json.loads(_node_output(result, "capture_pre_tree"))
        assert (context["source_branch"], context["mode"]) == (feature, "2-pass")
        passed_on = json.loads(_node_output(result, "reset_to_target"))
        assert passed_on == json.loads(_PLAN)["groups"]


def _node_output(result, node: str) -> str:
    return result.store.get_variable(
        result.run_id, f"nodes.{result._storage_key(node)}.output", "output"
    )
