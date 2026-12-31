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
"""
Focused per-script tests for the optimize node scripts.

The full optimize pipeline is exercised end-to-end through the real engine
by ``pipeline/tests/e2e/test_optimize_e2e_engine.py`` (the REQ-PIPELINE-052
engine-runtime harness). These tests cover the worktree-isolated redesign
(arch-002), the REQ-PACK-015 lightweight plumbing-based rewrite strategy, and
per-script failure modes a happy-path engine run does not reach, each by
invoking the scripts directly with crafted inputs:

- The rewrite runs in a dedicated scratch worktree and never touches the
  caller's working tree or HEAD (arch-002 problems 1 & 2).
- The pipeline works against a repository with NO ``origin`` remote
  (arch-002 problem 3).
- A source branch checked out in another worktree is refused cleanly.
- verify-tree-integrity preserves the scratch worktree on tree mismatch.
- The lightweight strategy (REQ-PACK-015) rebuilds the same commits through
  git plumbing against a temporary index, materializing no working copy, and
  produces a tree-identical history to the worktree-isolated strategy —
  including for an executable file, a symlink, and a file deletion.
"""

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

_SCRIPTS_DIR = (
    Path(__file__).parent.parent / "nodes" / "optimize" / "scripts"
)

# A copy of the artalized demo's sandbox seeder, so the pack's scripts are exercised against
# the same history the demo workspace is seeded with.
_SEED_SCRIPT = Path(__file__).resolve().parent / "fixtures" / "seed_git_sandbox.py"


def _load_seeder():
    """Import the sandbox seeder by path (tests/fixtures is not a package)."""
    spec = importlib.util.spec_from_file_location("seed_git_sandbox", _SEED_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

# Fixed optimization plan produced by the agent substitute:
# 4 source commits grouped into 2 semantic conventional commits.
_PLAN = json.dumps(
    {
        "groups": [
            {
                "message": "feat(auth): add login form with validation",
                "files": ["ui.py", "auth.py", "auth_helper.py"],
            },
            {
                "message": "feat(db): add database schema with migrations",
                "files": ["db.py", "db_migration.py"],
            },
        ]
    }
)


def _run(cmd, cwd, input_text=None, env=None, check=True):
    result = subprocess.run(
        cmd,
        cwd=cwd,
        input=input_text,
        capture_output=True,
        text=True,
        env=env or os.environ.copy(),
        check=False,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"Command {cmd!r} failed (rc={result.returncode}):\n"
            f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
        )
    return result


def _git(args, cwd, check=True):
    return _run(["git"] + args, cwd=cwd, check=check)


def _script(name):
    return str(_SCRIPTS_DIR / name)


def _state_path(local: Path) -> Path:
    """Shared optimize.state path — anchored to the common git dir."""
    return local / ".git" / "optimize.state"


def _build_feature_branch(local: Path):
    """Create the 4-commit ``feature-e2e`` branch used by the happy path."""
    feature = "feature-e2e"
    _git(["checkout", "-b", feature], cwd=local)

    (local / "ui.py").write_text("def login_form(): pass")
    _git(["add", "ui.py"], cwd=local)
    _git(["commit", "-m", "add auth login form"], cwd=local)

    (local / "db.py").write_text("def create_schema(): pass")
    _git(["add", "db.py"], cwd=local)
    _git(["commit", "-m", "add database schema"], cwd=local)

    (local / "auth.py").write_text("def validate(): pass")
    (local / "auth_helper.py").write_text("def helper(): pass")
    _git(["add", "auth.py", "auth_helper.py"], cwd=local)
    _git(["commit", "-m", "fix login validation"], cwd=local)

    (local / "db_migration.py").write_text("def migrate(): pass")
    _git(["add", "db_migration.py"], cwd=local)
    _git(["commit", "-m", "add migration scripts"], cwd=local)
    return feature


# A dedicated plan/fixture pair for TC-002's tree-hash-equality coverage. The
# plumbing path has to carry an executable bit, a symlink, and a deletion
# across explicitly (`--cacheinfo <mode>`, `--force-remove`); the
# worktree-isolated path gets all three for free from `git add`/the working
# tree. A fixture without them lets a broken plumbing implementation pass
# tree-hash equality, which would make the comparison worthless. Kept separate
# from `_build_feature_branch` / `_PLAN` so the four pre-existing
# worktree-isolated tests keep their current inputs unchanged.
_SPECIAL_PLAN = json.dumps(
    {
        "groups": [
            {
                "message": "feat(tooling): add executable script and symlink",
                "files": ["run.sh", "link-to-run.sh"],
            },
            {
                "message": "chore(cleanup): remove legacy file",
                "files": ["legacy.txt"],
            },
        ]
    }
)


def _build_special_repo(base_dir: Path):
    """Build an independent local repo (with origin) whose feature branch
    exercises the three plumbing hazards: an executable file, a symlink, and a
    file deleted relative to target. Returns (local_dir, feature_branch, env).

    ``legacy.txt`` is added to master (the target) BEFORE the feature branch is
    cut and then removed on the feature branch, so the group that removes it
    triggers a real `--force-remove` against a path the rewrite base
    (initially the target tree) still carries — not a file that never existed
    in either tree, which would exercise no deletion logic at all.
    """
    base_dir.mkdir(parents=True, exist_ok=True)
    remote = base_dir / "remote.git"
    local = base_dir / "local"

    remote.mkdir()
    _git(["init", "--bare", str(remote)], cwd=base_dir)

    local.mkdir()
    _git(["init", str(local)], cwd=base_dir)
    _git(["config", "user.email", "test@test.com"], cwd=local)
    _git(["config", "user.name", "Test User"], cwd=local)
    _git(["remote", "add", "origin", str(remote)], cwd=local)

    (local / "readme.txt").write_text("initial")
    (local / "legacy.txt").write_text("legacy content")
    _git(["add", "readme.txt", "legacy.txt"], cwd=local)
    _git(["commit", "-m", "chore: initial commit"], cwd=local)
    _git(["branch", "-M", "master"], cwd=local)
    _git(["push", "-u", "origin", "master"], cwd=local)

    feature = "feature-special"
    _git(["checkout", "-b", feature], cwd=local)

    script = local / "run.sh"
    script.write_text("#!/bin/sh\necho hi\n")
    os.chmod(script, 0o755)
    _git(["add", "run.sh"], cwd=local)
    _git(["commit", "-m", "feat(tooling): add executable run script"], cwd=local)

    link = local / "link-to-run.sh"
    os.symlink("run.sh", link)
    _git(["add", "link-to-run.sh"], cwd=local)
    _git(["commit", "-m", "feat(tooling): add symlink to run script"], cwd=local)

    _git(["rm", "legacy.txt"], cwd=local)
    _git(["commit", "-m", "chore(cleanup): remove legacy file"], cwd=local)

    _git(["push", "-u", "origin", feature], cwd=local)
    return local, feature, _commit_env()


def _commit_env():
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Test User",
            "GIT_AUTHOR_EMAIL": "test@test.com",
            "GIT_COMMITTER_NAME": "Test User",
            "GIT_COMMITTER_EMAIL": "test@test.com",
        }
    )
    return env


@pytest.fixture()
def git_repo(tmp_path):
    """Local repo WITH a bare ``origin`` remote and a 4-commit feature branch.

    Returns (local_dir, feature_branch, script_env). The caller is left on the
    feature branch.
    """
    remote = tmp_path / "remote.git"
    local = tmp_path / "local"

    remote.mkdir()
    _git(["init", "--bare", str(remote)], cwd=tmp_path)

    local.mkdir()
    _git(["init", str(local)], cwd=tmp_path)
    _git(["config", "user.email", "test@test.com"], cwd=local)
    _git(["config", "user.name", "Test User"], cwd=local)
    _git(["remote", "add", "origin", str(remote)], cwd=local)

    (local / "readme.txt").write_text("initial")
    _git(["add", "readme.txt"], cwd=local)
    _git(["commit", "-m", "chore: initial commit"], cwd=local)
    _git(["branch", "-M", "master"], cwd=local)
    _git(["push", "-u", "origin", "master"], cwd=local)

    feature = _build_feature_branch(local)
    _git(["push", "-u", "origin", feature], cwd=local)

    return local, feature, _commit_env()


@pytest.fixture()
def git_repo_no_origin(tmp_path):
    """Local-only repo with NO remote at all (arch-002 problem 3).

    Mirrors the demo sandbox: a ``master`` mainline branch plus a 4-commit
    ``feature-e2e`` branch, no ``origin``. Returns (local_dir, feature, env).
    """
    local = tmp_path / "local-no-origin"
    local.mkdir()
    _git(["init", str(local)], cwd=tmp_path)
    _git(["config", "user.email", "test@test.com"], cwd=local)
    _git(["config", "user.name", "Test User"], cwd=local)

    (local / "readme.txt").write_text("initial")
    _git(["add", "readme.txt"], cwd=local)
    _git(["commit", "-m", "chore: initial commit"], cwd=local)
    _git(["branch", "-M", "master"], cwd=local)

    feature = _build_feature_branch(local)
    return local, feature, _commit_env()


def _run_rewrite_with_plan(local, env, source_branch, plan, strategy="", target_branch=""):
    """Drive check → create → capture → reset → execute → validate → verify →
    apply → cleanup → summarize with an explicit plan. Returns the summarize
    stage result (the terminal node, whose stdout is the human-readable run
    summary). `strategy` is placed into the JSON payload handed to
    check-preconditions.sh (empty string means "setting absent")."""
    payload = json.dumps(
        {
            "source_branch": source_branch,
            "target_branch": target_branch,
            "mode": "default",
            "strategy": strategy,
        }
    )
    _run(["bash", _script("check-preconditions.sh")], cwd=local, input_text=payload, env=env)
    _run(["bash", _script("create-side-branch.sh")], cwd=local, input_text="", env=env)
    _run(["bash", _script("capture-pre-tree.sh")], cwd=local, input_text="", env=env)
    _run(["bash", _script("reset-to-target.sh")], cwd=local, input_text=plan, env=env)
    exec_result = _run(["bash", _script("execute-plan.sh")], cwd=local, input_text=plan, env=env)
    _run(["bash", _script("validate-commits.sh")], cwd=local, input_text=exec_result.stdout, env=env)
    _run(["bash", _script("verify-tree-integrity.sh")], cwd=local, input_text="{}", env=env)
    _run(["bash", _script("apply-to-working.sh")], cwd=local, input_text="{}", env=env)
    _run(["bash", _script("cleanup-side-branch.sh")], cwd=local, input_text="{}", env=env)
    return _run(["bash", _script("summarize.sh")], cwd=local, input_text="{}", env=env)


def _run_full_rewrite(local, env, source_branch, target_branch="", strategy=""):
    """Drive the fixed two-group `_PLAN` through `_run_rewrite_with_plan`. Every
    pre-existing call site omits `strategy`, which keeps the four pre-existing
    worktree-isolated tests running through the same code path they ran
    through before REQ-PACK-015 (an empty strategy is the "setting absent"
    case check-preconditions.sh silently defaults to worktree-isolated)."""
    return _run_rewrite_with_plan(
        local, env, source_branch, _PLAN, strategy=strategy, target_branch=target_branch
    )


class TestGitOptimizeWorktreeIsolation:
    """arch-002: the rewrite runs in a scratch worktree and never mutates the
    caller's tree; a missing ``origin`` is tolerated."""

    def test_full_rewrite_leaves_caller_tree_untouched(self, git_repo):
        """Happy path: caller stands on an UNRELATED branch; the source branch
        is optimized in a scratch worktree and the caller's tree/HEAD never
        change (arch-002 problems 1 & 2)."""
        local, feature, env = git_repo

        # Caller stands on master — a different branch than the one optimized.
        _git(["checkout", "master"], cwd=local)
        caller_head_before = _git(["rev-parse", "HEAD"], cwd=local).stdout.strip()
        source_tip_before = _git(["rev-parse", feature], cwd=local).stdout.strip()

        _run_full_rewrite(local, env, source_branch=feature)

        # The caller's branch and HEAD are unchanged.
        assert _git(["branch", "--show-current"], cwd=local).stdout.strip() == "master"
        assert _git(["rev-parse", "HEAD"], cwd=local).stdout.strip() == caller_head_before
        assert _git(["status", "--porcelain"], cwd=local).stdout == ""

        # The source branch advanced to the optimized (2-commit) history.
        source_tip_after = _git(["rev-parse", feature], cwd=local).stdout.strip()
        assert source_tip_after != source_tip_before
        log = _git(
            ["log", "master..%s" % feature, "--pretty=format:%s"], cwd=local
        ).stdout.strip().splitlines()
        assert log == [
            "feat(db): add database schema with migrations",
            "feat(auth): add login form with validation",
        ]

        # The scratch worktree and temp branch are cleaned up.
        assert not _git(["branch", "--list", f"{feature}-optimize"], cwd=local).stdout.strip()
        worktrees = _git(["worktree", "list"], cwd=local).stdout
        assert f"{feature}-optimize" not in worktrees
        assert not _state_path(local).exists()

    def test_summarize_emits_human_readable_result(self, git_repo):
        """arch-003: the terminal summarize node reports source/target/mode, the
        history count before -> after, tree-integrity confirmation, the new commit
        list, and the next-step force-push — and consumes the run state file."""
        local, feature, env = git_repo
        _git(["checkout", "master"], cwd=local)

        summary = _run_full_rewrite(local, env, source_branch=feature).stdout

        assert "optimization applied" in summary
        assert feature in summary  # the source branch is named
        # The feature branch is 4 commits ahead of master; the fixed plan groups
        # them into 2 conventional commits.
        assert "4 commits -> 2 commits" in summary
        assert "verified identical" in summary  # tree-integrity confirmation
        assert "feat(auth): add login form with validation" in summary
        assert "feat(db): add database schema with migrations" in summary
        assert f"git push --force-with-lease origin {feature}" in summary
        # The terminal node consumed the shared run-state file.
        assert not _state_path(local).exists()

    def test_full_rewrite_works_without_origin(self, git_repo_no_origin):
        """The full rewrite completes against a repo with NO remote, falling
        back to the local target branch (arch-002 problem 3)."""
        local, feature, env = git_repo_no_origin
        assert _git(["remote"], cwd=local).stdout.strip() == ""

        _git(["checkout", "master"], cwd=local)
        source_tip_before = _git(["rev-parse", feature], cwd=local).stdout.strip()

        _run_full_rewrite(local, env, source_branch=feature, target_branch="master")

        source_tip_after = _git(["rev-parse", feature], cwd=local).stdout.strip()
        assert source_tip_after != source_tip_before
        log = _git(
            ["log", "master..%s" % feature, "--pretty=format:%s"], cwd=local
        ).stdout.strip().splitlines()
        assert len(log) == 2

    def test_full_rewrite_when_caller_stands_on_source(self, git_repo):
        """Optimizing the branch the caller is currently standing on is allowed:
        the rewrite still runs in a scratch worktree and apply fast-forwards the
        caller's branch to the (content-identical) optimized history without
        changing any working-tree file."""
        local, feature, env = git_repo
        # git_repo leaves the caller on `feature` (the source branch).
        assert _git(["branch", "--show-current"], cwd=local).stdout.strip() == feature
        (local / "untracked-keepme.txt").write_text("local scratch")
        source_tip_before = _git(["rev-parse", feature], cwd=local).stdout.strip()

        _run_full_rewrite(local, env, source_branch=feature)

        assert _git(["branch", "--show-current"], cwd=local).stdout.strip() == feature
        source_tip_after = _git(["rev-parse", feature], cwd=local).stdout.strip()
        assert source_tip_after != source_tip_before
        log = _git(
            ["log", "master..%s" % feature, "--pretty=format:%s"], cwd=local
        ).stdout.strip().splitlines()
        assert len(log) == 2
        # The reset is content-preserving: tracked files match the optimized
        # tree and the untracked local file is left in place.
        assert (local / "untracked-keepme.txt").read_text() == "local scratch"
        assert not _git(["branch", "--list", f"{feature}-optimize"], cwd=local).stdout.strip()

    def test_source_branch_checked_out_elsewhere_is_refused(self, git_repo):
        """check-preconditions refuses when the source branch is checked out in
        another worktree (arch-002 problem 1)."""
        local, feature, env = git_repo
        _git(["checkout", "master"], cwd=local)

        # Put the feature branch into a separate linked worktree.
        other_wt = local.parent / "other-wt"
        _git(["worktree", "add", str(other_wt), feature], cwd=local)

        result = _run(
            ["bash", _script("check-preconditions.sh")],
            cwd=local,
            input_text=json.dumps(
                {"source_branch": feature, "target_branch": "", "mode": "default"}
            ),
            env=env,
            check=False,
        )
        assert result.returncode != 0
        assert "checked out in another worktree" in result.stderr

    def test_preconditions_does_not_switch_caller_branch(self, git_repo):
        """check-preconditions resolves the source branch by ref and leaves the
        caller standing where they were (arch-002 problem 2 — supersedes the
        former arch-001 'switches to source branch' behaviour)."""
        local, feature, env = git_repo
        _git(["checkout", "master"], cwd=local)

        result = _run(
            ["bash", _script("check-preconditions.sh")],
            cwd=local,
            input_text=json.dumps(
                {"source_branch": feature, "target_branch": "", "mode": "default"}
            ),
            env=env,
        )
        assert result.returncode == 0
        # The caller is STILL on master — the source branch was not checked out.
        assert _git(["branch", "--show-current"], cwd=local).stdout.strip() == "master"
        state = _state_path(local).read_text()
        assert f"SOURCE_BRANCH={feature}" in state


class TestGitOptimizeFailureModes:
    """Per-script failure-mode tests the happy path does not reach."""

    def test_tree_integrity_check_catches_mismatch(self, git_repo):
        """verify-tree-integrity exits non-zero and preserves the scratch
        worktree + side branch on tree mismatch."""
        local, feature, env = git_repo

        payload = json.dumps(
            {"source_branch": feature, "target_branch": "", "mode": "default"}
        )
        _run(["bash", _script("check-preconditions.sh")], cwd=local, input_text=payload, env=env)
        _run(["bash", _script("create-side-branch.sh")], cwd=local, input_text="", env=env)
        _run(["bash", _script("capture-pre-tree.sh")], cwd=local, input_text="", env=env)
        _run(["bash", _script("reset-to-target.sh")], cwd=local, input_text=_PLAN, env=env)
        exec_result = _run(["bash", _script("execute-plan.sh")], cwd=local, input_text=_PLAN, env=env)
        _run(["bash", _script("validate-commits.sh")], cwd=local, input_text=exec_result.stdout, env=env)

        # Tamper inside the scratch worktree to corrupt the tree hash.
        state = _state_path(local).read_text()
        worktree_dir = [
            line.split("=", 1)[1]
            for line in state.splitlines()
            if line.startswith("WORKTREE_DIR=")
        ][0]
        wt = Path(worktree_dir)
        (wt / "tamper.txt").write_text("injected")
        _git(["add", "tamper.txt"], cwd=wt)
        _git(["commit", "-m", "chore: tamper"], cwd=wt)

        result = _run(
            ["bash", _script("verify-tree-integrity.sh")],
            cwd=local,
            input_text="{}",
            env=env,
            check=False,
        )
        assert result.returncode != 0, "Expected non-zero exit when tree hash mismatches"
        assert _git(
            ["branch", "--list", f"{feature}-optimize"], cwd=local
        ).stdout.strip(), "Side branch must be preserved after tree hash mismatch"

    def test_2pass_mode_accepted_by_preconditions(self, git_repo):
        """check-preconditions accepts '2-pass' mode and stores it in the state file."""
        local, feature, env = git_repo

        result = _run(
            ["bash", _script("check-preconditions.sh")],
            cwd=local,
            input_text=json.dumps(
                {"source_branch": feature, "target_branch": "", "mode": "2-pass"}
            ),
            env=env,
        )
        assert result.returncode == 0
        assert "MODE=2-pass" in _state_path(local).read_text()

    def test_missing_source_branch_input_fails_clearly(self, git_repo):
        """A source_branch that does not exist fails the precondition cleanly."""
        local, feature, env = git_repo

        result = _run(
            ["bash", _script("check-preconditions.sh")],
            cwd=local,
            input_text=json.dumps(
                {"source_branch": "no-such-branch", "target_branch": "", "mode": "default"}
            ),
            env=env,
            check=False,
        )
        assert result.returncode != 0
        assert "does not exist" in result.stderr

    def test_create_side_branch_reclaims_stale_leftover(self, git_repo):
        """bug-010 (supersedes the old collision-fails behaviour): a leftover
        scratch worktree + `<source>-optimize` branch from a prior failed run is
        reclaimed (discarded) so create-side-branch proceeds instead of bricking
        every subsequent run with 'already exists'."""
        local, feature, env = git_repo

        payload = json.dumps(
            {"source_branch": feature, "target_branch": "", "mode": "default"}
        )
        _run(["bash", _script("check-preconditions.sh")], cwd=local, input_text=payload, env=env)
        # First create leaves a scratch worktree + branch (as a failed run would).
        _run(["bash", _script("create-side-branch.sh")], cwd=local, input_text="", env=env)
        assert _git(
            ["branch", "--list", f"{feature}-optimize"], cwd=local
        ).stdout.strip(), "precondition: leftover branch present"

        # A second create with the leftover in place must reclaim and succeed —
        # NOT fail 'already exists'.
        result = _run(
            ["bash", _script("create-side-branch.sh")],
            cwd=local,
            input_text="",
            env=env,
            check=False,
        )
        assert result.returncode == 0, (
            f"create-side-branch must reclaim a stale leftover and proceed "
            f"(bug-010); stderr: {result.stderr!r}"
        )
        assert "Reclaiming leftover scratch artifacts" in result.stderr
        # The fresh scratch worktree is present and on the temp branch.
        worktrees = _git(["worktree", "list"], cwd=local).stdout
        assert f"{feature}-optimize" in worktrees

    def test_full_rewrite_succeeds_after_a_prior_leftover(self, git_repo):
        """bug-010 end-to-end: a leftover from a prior aborted run does not block
        a fresh full rewrite — the run reclaims and completes."""
        local, feature, env = git_repo

        # Simulate a prior run that aborted after create-side-branch: leave a
        # scratch worktree + branch behind.
        payload = json.dumps(
            {"source_branch": feature, "target_branch": "", "mode": "default"}
        )
        _run(["bash", _script("check-preconditions.sh")], cwd=local, input_text=payload, env=env)
        _run(["bash", _script("create-side-branch.sh")], cwd=local, input_text="", env=env)

        # A fresh full run reclaims the leftover and completes.
        _run_full_rewrite(local, env, source_branch=feature)

        log = (
            _git(["log", "origin/master..%s" % feature, "--pretty=format:%s"], cwd=local)
            .stdout.strip()
            .splitlines()
        )
        assert log == [
            "feat(db): add database schema with migrations",
            "feat(auth): add login form with validation",
        ]
        assert not _git(
            ["branch", "--list", f"{feature}-optimize"], cwd=local
        ).stdout.strip(), "scratch branch cleaned up after a successful rerun"


class TestGitOptimizeLightweightStrategy:
    """REQ-PACK-015: the lightweight strategy rebuilds the same commits through
    git plumbing against a temporary index (no `git worktree add`, no checkout
    of the caller's tree) and moves the source branch ref to the rebuilt tip.
    Strategy selection itself (default/absent/unrecognised) is also covered
    here since it is inseparable from proving the lightweight path actually
    ran."""

    def test_lightweight_rewrite_leaves_caller_tree_untouched(self, git_repo):
        """TC-001/AC-001: mirrors
        test_full_rewrite_leaves_caller_tree_untouched on the lightweight
        path. The source branch moves, the rewritten history is the two
        expected conventional commits, and the caller's working tree, index
        and current branch are unchanged."""
        local, feature, env = git_repo

        _git(["checkout", "master"], cwd=local)
        caller_head_before = _git(["rev-parse", "HEAD"], cwd=local).stdout.strip()
        source_tip_before = _git(["rev-parse", feature], cwd=local).stdout.strip()

        _run_full_rewrite(local, env, source_branch=feature, strategy="lightweight")

        assert _git(["branch", "--show-current"], cwd=local).stdout.strip() == "master"
        assert _git(["rev-parse", "HEAD"], cwd=local).stdout.strip() == caller_head_before
        assert _git(["status", "--porcelain"], cwd=local).stdout == ""

        source_tip_after = _git(["rev-parse", feature], cwd=local).stdout.strip()
        assert source_tip_after != source_tip_before
        log = _git(
            ["log", "master..%s" % feature, "--pretty=format:%s"], cwd=local
        ).stdout.strip().splitlines()
        assert log == [
            "feat(db): add database schema with migrations",
            "feat(auth): add login form with validation",
        ]

    def test_both_strategies_produce_an_identical_tree(self, tmp_path):
        """TC-002/AC-002: lightweight and worktree-isolated produce a
        byte-identical final tree for the same input, including an executable
        file, a symlink, and a file deleted relative to target — this is the
        check that catches a lost executable bit, a dereferenced symlink or an
        unapplied deletion in the plumbing path."""
        worktree_local, worktree_feature, worktree_env = _build_special_repo(
            tmp_path / "worktree-repo"
        )
        _run_rewrite_with_plan(
            worktree_local,
            worktree_env,
            worktree_feature,
            _SPECIAL_PLAN,
            strategy="worktree-isolated",
        )
        worktree_tree = _git(
            ["rev-parse", "%s^{tree}" % worktree_feature], cwd=worktree_local
        ).stdout.strip()

        lightweight_local, lightweight_feature, lightweight_env = _build_special_repo(
            tmp_path / "lightweight-repo"
        )
        _run_rewrite_with_plan(
            lightweight_local,
            lightweight_env,
            lightweight_feature,
            _SPECIAL_PLAN,
            strategy="lightweight",
        )
        lightweight_tree = _git(
            ["rev-parse", "%s^{tree}" % lightweight_feature], cwd=lightweight_local
        ).stdout.strip()

        assert worktree_tree == lightweight_tree

    def test_absent_strategy_defaults_to_worktree_isolated(self, git_repo):
        """TC-002/AC-002: an absent `strategy` setting silently falls back to
        worktree-isolated — no warning, since an unconfigured workspace is
        normal, not an error — and a run driven with it actually creates the
        scratch worktree."""
        local, feature, env = git_repo

        payload = json.dumps(
            {"source_branch": feature, "target_branch": "", "mode": "default", "strategy": ""}
        )
        result = _run(
            ["bash", _script("check-preconditions.sh")], cwd=local, input_text=payload, env=env
        )
        assert "WARNING" not in result.stderr
        assert "STRATEGY=worktree-isolated" in _state_path(local).read_text()

        _run(["bash", _script("create-side-branch.sh")], cwd=local, input_text="", env=env)
        state = _state_path(local).read_text()
        assert "WORKTREE_DIR=" in state
        worktree_dir = [
            line.split("=", 1)[1]
            for line in state.splitlines()
            if line.startswith("WORKTREE_DIR=")
        ][0]
        assert Path(worktree_dir).exists()

    def test_unrecognised_strategy_warns_and_falls_back(self, git_repo):
        """TC-002/AC-002: an unrecognised strategy value warns on stderr,
        naming the rejected value, and falls back to worktree-isolated rather
        than aborting — contrast with an invalid `mode`, which still hard-fails.
        The asymmetry is deliberate (strategy is a performance-equivalent
        execution path with a safe fallback; mode is a rewrite semantic the
        caller explicitly asked for) and is pinned here, not left to drift."""
        local, feature, env = git_repo

        payload = json.dumps(
            {"source_branch": feature, "target_branch": "", "mode": "default", "strategy": "banana"}
        )
        result = _run(
            ["bash", _script("check-preconditions.sh")], cwd=local, input_text=payload, env=env
        )
        assert result.returncode == 0
        assert "STRATEGY=worktree-isolated" in _state_path(local).read_text()
        assert "unrecognised strategy 'banana'" in result.stderr

        invalid_mode_result = _run(
            ["bash", _script("check-preconditions.sh")],
            cwd=local,
            input_text=json.dumps(
                {"source_branch": feature, "target_branch": "", "mode": "not-a-real-mode"}
            ),
            env=env,
            check=False,
        )
        assert invalid_mode_result.returncode != 0

    def test_lightweight_tree_integrity_check_catches_mismatch(self, git_repo):
        """TC-003/AC-003: mirrors test_tree_integrity_check_catches_mismatch on
        the lightweight path. There is no scratch worktree to tamper with, so
        the mismatch is forced by corrupting the captured PRE_TREE directly;
        verify-tree-integrity still exits non-zero, reports both hashes, and
        the source branch is left at its original sha (apply never runs)."""
        local, feature, env = git_repo
        source_tip_before = _git(["rev-parse", feature], cwd=local).stdout.strip()

        payload = json.dumps(
            {"source_branch": feature, "target_branch": "", "mode": "default", "strategy": "lightweight"}
        )
        _run(["bash", _script("check-preconditions.sh")], cwd=local, input_text=payload, env=env)
        _run(["bash", _script("create-side-branch.sh")], cwd=local, input_text="", env=env)
        _run(["bash", _script("capture-pre-tree.sh")], cwd=local, input_text="", env=env)
        _run(["bash", _script("reset-to-target.sh")], cwd=local, input_text=_PLAN, env=env)
        exec_result = _run(["bash", _script("execute-plan.sh")], cwd=local, input_text=_PLAN, env=env)
        _run(["bash", _script("validate-commits.sh")], cwd=local, input_text=exec_result.stdout, env=env)

        state_before = _state_path(local).read_text()
        rebuilt_head = [
            line.split("=", 1)[1]
            for line in state_before.splitlines()
            if line.startswith("REBUILT_HEAD=")
        ][-1]
        expected_current_tree = _git(
            ["rev-parse", "%s^{tree}" % rebuilt_head], cwd=local
        ).stdout.strip()

        corrupted_pre_tree = "0" * 40
        corrupted_state = "\n".join(
            line if not line.startswith("PRE_TREE=") else f"PRE_TREE={corrupted_pre_tree}"
            for line in state_before.splitlines()
        )
        _state_path(local).write_text(corrupted_state + "\n")

        result = _run(
            ["bash", _script("verify-tree-integrity.sh")],
            cwd=local,
            input_text="{}",
            env=env,
            check=False,
        )
        assert result.returncode != 0, "Expected non-zero exit when tree hash mismatches"
        assert corrupted_pre_tree in result.stderr
        assert expected_current_tree in result.stderr

        source_tip_after = _git(["rev-parse", feature], cwd=local).stdout.strip()
        assert source_tip_after == source_tip_before, "apply-to-working must never run past the gate"

    def test_lightweight_source_branch_checked_out_elsewhere_is_refused(self, git_repo):
        """TC-003/AC-003: mirrors test_source_branch_checked_out_elsewhere_is_refused
        with strategy='lightweight' — the checked-out-elsewhere guard lives in
        check-preconditions.sh and is strategy-independent, so a second linked
        worktree holding the source branch is refused identically."""
        local, feature, env = git_repo
        _git(["checkout", "master"], cwd=local)

        other_wt = local.parent / "other-wt-lightweight"
        _git(["worktree", "add", str(other_wt), feature], cwd=local)

        result = _run(
            ["bash", _script("check-preconditions.sh")],
            cwd=local,
            input_text=json.dumps(
                {
                    "source_branch": feature,
                    "target_branch": "",
                    "mode": "default",
                    "strategy": "lightweight",
                }
            ),
            env=env,
            check=False,
        )
        assert result.returncode != 0
        assert "checked out in another worktree" in result.stderr

    def test_lightweight_materializes_no_working_copy(self, git_repo):
        """TC-004/AC-004: no `git worktree list` entry, no new entry under the
        common git dir's `optimize-worktrees/`, no `<source>-optimize` branch
        at any point during the run (checked right after create-side-branch,
        not only at the end — a create-then-delete would pass an
        end-state-only assertion), and the temp index file does not survive
        the run."""
        local, feature, env = git_repo
        _git(["checkout", "master"], cwd=local)

        worktrees_before = _git(["worktree", "list", "--porcelain"], cwd=local).stdout
        common_dir = Path(
            _git(
                ["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=local
            ).stdout.strip()
        )
        optimize_worktrees_dir = common_dir / "optimize-worktrees"
        entries_before = (
            set(optimize_worktrees_dir.iterdir()) if optimize_worktrees_dir.exists() else set()
        )

        payload = json.dumps(
            {"source_branch": feature, "target_branch": "", "mode": "default", "strategy": "lightweight"}
        )
        _run(["bash", _script("check-preconditions.sh")], cwd=local, input_text=payload, env=env)
        _run(["bash", _script("create-side-branch.sh")], cwd=local, input_text="", env=env)

        assert not _git(
            ["branch", "--list", f"{feature}-optimize"], cwd=local
        ).stdout.strip(), "no side branch must exist even mid-run"

        _run(["bash", _script("capture-pre-tree.sh")], cwd=local, input_text="", env=env)
        _run(["bash", _script("reset-to-target.sh")], cwd=local, input_text=_PLAN, env=env)
        exec_result = _run(["bash", _script("execute-plan.sh")], cwd=local, input_text=_PLAN, env=env)
        _run(["bash", _script("validate-commits.sh")], cwd=local, input_text=exec_result.stdout, env=env)
        _run(["bash", _script("verify-tree-integrity.sh")], cwd=local, input_text="{}", env=env)
        _run(["bash", _script("apply-to-working.sh")], cwd=local, input_text="{}", env=env)
        _run(["bash", _script("cleanup-side-branch.sh")], cwd=local, input_text="{}", env=env)
        _run(["bash", _script("summarize.sh")], cwd=local, input_text="{}", env=env)

        assert _git(["worktree", "list", "--porcelain"], cwd=local).stdout == worktrees_before
        entries_after = (
            set(optimize_worktrees_dir.iterdir()) if optimize_worktrees_dir.exists() else set()
        )
        assert entries_after == entries_before
        assert not _git(["branch", "--list", f"{feature}-optimize"], cwd=local).stdout.strip()
        assert not (common_dir / "optimize-index.tmp").exists()

    def test_lightweight_moves_source_branch_ref_to_rebuilt_tip(self, git_repo):
        """TC-005/AC-001/AC-005: the source branch's sha after the run equals
        the REBUILT_HEAD recorded in the state file just before
        apply-to-working ran."""
        local, feature, env = git_repo
        _git(["checkout", "master"], cwd=local)

        payload = json.dumps(
            {"source_branch": feature, "target_branch": "", "mode": "default", "strategy": "lightweight"}
        )
        _run(["bash", _script("check-preconditions.sh")], cwd=local, input_text=payload, env=env)
        _run(["bash", _script("create-side-branch.sh")], cwd=local, input_text="", env=env)
        _run(["bash", _script("capture-pre-tree.sh")], cwd=local, input_text="", env=env)
        _run(["bash", _script("reset-to-target.sh")], cwd=local, input_text=_PLAN, env=env)
        exec_result = _run(["bash", _script("execute-plan.sh")], cwd=local, input_text=_PLAN, env=env)
        _run(["bash", _script("validate-commits.sh")], cwd=local, input_text=exec_result.stdout, env=env)
        _run(["bash", _script("verify-tree-integrity.sh")], cwd=local, input_text="{}", env=env)

        rebuilt_head_before_apply = [
            line.split("=", 1)[1]
            for line in _state_path(local).read_text().splitlines()
            if line.startswith("REBUILT_HEAD=")
        ][-1]

        _run(["bash", _script("apply-to-working.sh")], cwd=local, input_text="{}", env=env)

        source_tip_after = _git(["rev-parse", feature], cwd=local).stdout.strip()
        assert source_tip_after == rebuilt_head_before_apply

    def test_lightweight_rewrite_works_without_origin(self, git_repo_no_origin):
        """TC-005/AC-005: mirrors test_full_rewrite_works_without_origin — the
        lightweight rewrite completes against a repo with NO remote, falling
        back to the local target branch."""
        local, feature, env = git_repo_no_origin
        assert _git(["remote"], cwd=local).stdout.strip() == ""

        _git(["checkout", "master"], cwd=local)
        source_tip_before = _git(["rev-parse", feature], cwd=local).stdout.strip()

        _run_full_rewrite(
            local, env, source_branch=feature, target_branch="master", strategy="lightweight"
        )

        source_tip_after = _git(["rev-parse", feature], cwd=local).stdout.strip()
        assert source_tip_after != source_tip_before
        log = _git(
            ["log", "master..%s" % feature, "--pretty=format:%s"], cwd=local
        ).stdout.strip().splitlines()
        assert len(log) == 2

    def test_lightweight_rewrite_when_caller_stands_on_source(self, git_repo):
        """TC-005/AC-005: mirrors test_full_rewrite_when_caller_stands_on_source
        — the SOURCE_IN_CALLER_TREE=1 apply path works on the lightweight
        strategy too, leaving working-tree content unchanged."""
        local, feature, env = git_repo
        assert _git(["branch", "--show-current"], cwd=local).stdout.strip() == feature
        (local / "untracked-keepme.txt").write_text("local scratch")
        source_tip_before = _git(["rev-parse", feature], cwd=local).stdout.strip()

        _run_full_rewrite(local, env, source_branch=feature, strategy="lightweight")

        assert _git(["branch", "--show-current"], cwd=local).stdout.strip() == feature
        source_tip_after = _git(["rev-parse", feature], cwd=local).stdout.strip()
        assert source_tip_after != source_tip_before
        log = _git(
            ["log", "master..%s" % feature, "--pretty=format:%s"], cwd=local
        ).stdout.strip().splitlines()
        assert len(log) == 2
        assert (local / "untracked-keepme.txt").read_text() == "local scratch"
        assert not _git(["branch", "--list", f"{feature}-optimize"], cwd=local).stdout.strip()



class TestOptimizePlanHandover:
    """What the agent is told, and what happens to the plan it hands back."""

    @staticmethod
    def _capture(local, env, source, **payload):
        values = json.dumps({"source_branch": source, **payload})
        _run(["bash", _script("check-preconditions.sh")], cwd=local, input_text=values, env=env)
        _run(["bash", _script("create-side-branch.sh")], cwd=local, input_text="", env=env)
        captured = _run(["bash", _script("capture-pre-tree.sh")], cwd=local, input_text="", env=env)
        return json.loads(captured.stdout)

    def test_the_agent_is_told_the_branches_the_mode_and_the_base(self, git_repo):
        local, feature, env = git_repo
        context = self._capture(local, env, feature, mode="2-pass")
        assert context == {
            "source_branch": feature,
            "target_branch": "master",
            "mode": "2-pass",
            "source_ref": context["source_ref"],
            "base_commit": _git(["rev-parse", "master"], cwd=local).stdout.strip(),
            "pre_tree": _git(["rev-parse", f"{feature}^{{tree}}"], cwd=local).stdout.strip(),
        }
        resolved = _git(["rev-parse", context["source_ref"]], cwd=local).stdout
        assert resolved == _git(["rev-parse", feature], cwd=local).stdout

    @pytest.mark.parametrize("strategy", ["worktree-isolated", "lightweight"])
    def test_a_missing_plan_fails_with_a_message(self, git_repo, strategy):
        local, feature, env = git_repo
        self._capture(local, env, feature, strategy=strategy)
        _run(["bash", _script("reset-to-target.sh")], cwd=local, input_text="", env=env)
        result = _run(
            ["bash", _script("execute-plan.sh")],
            cwd=local,
            input_text="The plan is recorded.",
            env=env,
            check=False,
        )
        assert result.returncode != 0
        assert "does not contain a valid plan JSON" in result.stderr

    @pytest.mark.parametrize("strategy", ["worktree-isolated", "lightweight"])
    def test_work_the_target_gained_meanwhile_is_not_undone(self, git_repo, strategy):
        """The new commits hold only what the branch changed, not the target's newer work."""
        local, feature, env = git_repo
        _git(["checkout", "master"], cwd=local)
        (local / "newer.txt").write_text("made on the target\n")
        _git(["add", "newer.txt"], cwd=local)
        _git(["commit", "-m", "feat: newer work"], cwd=local)
        _git(["push", "origin", "master"], cwd=local)

        _run_full_rewrite(local, env, feature, strategy=strategy)

        touched = _git(["log", "--name-only", "--format=", f"master..{feature}"], cwd=local).stdout
        assert "newer.txt" not in touched
        _git(["merge", "--no-edit", feature], cwd=local)
        assert (local / "newer.txt").exists()

    @pytest.mark.parametrize("strategy", ["worktree-isolated", "lightweight"])
    def test_a_branch_name_is_never_run_as_a_command(self, git_repo, strategy):
        local, feature, env = git_repo
        hostile = "topic/$(touch${IFS}owned)"
        _git(["branch", hostile, feature], cwd=local)
        _run_full_rewrite(local, env, hostile, strategy=strategy)
        assert not list(local.rglob("owned"))
        subjects = _git(["log", "--format=%s", f"master..{hostile}"], cwd=local).stdout.splitlines()
        assert len(subjects) == 2


class TestDemoSandboxSeeder:
    """bug-005: the demo sandbox must carry optimizable history so the
    optimize pipeline can run end-to-end (Demo Is the Living Reference).
    The committed seeder builds feature/payments several messy commits ahead of
    develop in a local-only (no-origin) repo."""

    # Plan the agent_analyze_plan node would emit for the seeded messy history:
    # the six fixup-style commits squash into two clean Conventional Commits.
    _SEED_PLAN = json.dumps(
        {
            "groups": [
                {
                    "message": "feat(payments): add charge and refund handling",
                    "files": ["payments.py", "refund.py"],
                },
                {
                    "message": "test(payments): add charge tests",
                    "files": ["test_payments.py"],
                },
            ]
        }
    )

    def test_seeded_sandbox_has_optimizable_history(self, tmp_path):
        seeder = _load_seeder()
        ws = tmp_path / "sandbox"
        ws.mkdir()
        seeder.seed_sandbox(ws)

        env = _commit_env()
        ahead = int(
            _git(
                ["rev-list", "--count", "develop..feature/payments"], cwd=ws
            ).stdout.strip()
        )
        assert ahead == len(seeder._SOURCE_COMMITS) > 0
        # Filler branches exist but carry no optimizable history.
        for branch in ["feature/login", "hotfix/crash", "release/1.4", "main"]:
            assert _git(["branch", "--list", branch], cwd=ws).stdout.strip()
        # Local-only sandbox: no origin remote.
        assert _git(["remote"], cwd=ws).stdout.strip() == ""
        # The caller is left on develop (an unrelated branch to the source).
        assert _git(["branch", "--show-current"], cwd=ws).stdout.strip() == "develop"

    def test_seeder_is_idempotent(self, tmp_path):
        seeder = _load_seeder()
        ws = tmp_path / "sandbox"
        ws.mkdir()
        seeder.seed_sandbox(ws)
        before = _git(["rev-parse", "feature/payments"], cwd=ws).stdout.strip()
        seeder.seed_sandbox(ws)  # second run must be a no-op
        after = _git(["rev-parse", "feature/payments"], cwd=ws).stdout.strip()
        assert before == after

    def test_optimize_runs_end_to_end_on_seeded_sandbox(self, tmp_path):
        """The documented demo combo (feature/payments -> develop) optimizes the
        six messy commits into two clean ones via the full node chain."""
        seeder = _load_seeder()
        ws = tmp_path / "sandbox"
        ws.mkdir()
        seeder.seed_sandbox(ws)
        env = _commit_env()

        payload = json.dumps(
            {
                "source_branch": "feature/payments",
                "target_branch": "develop",
                "mode": "default",
            }
        )
        _run(["bash", _script("check-preconditions.sh")], cwd=ws, input_text=payload, env=env)
        _run(["bash", _script("create-side-branch.sh")], cwd=ws, input_text="", env=env)
        _run(["bash", _script("capture-pre-tree.sh")], cwd=ws, input_text="", env=env)
        _run(["bash", _script("reset-to-target.sh")], cwd=ws, input_text=self._SEED_PLAN, env=env)
        exec_result = _run(
            ["bash", _script("execute-plan.sh")], cwd=ws, input_text=self._SEED_PLAN, env=env
        )
        _run(["bash", _script("validate-commits.sh")], cwd=ws, input_text=exec_result.stdout, env=env)
        _run(["bash", _script("verify-tree-integrity.sh")], cwd=ws, input_text="{}", env=env)
        _run(["bash", _script("apply-to-working.sh")], cwd=ws, input_text="{}", env=env)
        _run(["bash", _script("cleanup-side-branch.sh")], cwd=ws, input_text="{}", env=env)
        summary = _run(["bash", _script("summarize.sh")], cwd=ws, input_text="{}", env=env).stdout

        log = (
            _git(["log", "develop..feature/payments", "--pretty=format:%s"], cwd=ws)
            .stdout.strip()
            .splitlines()
        )
        assert log == [
            "test(payments): add charge tests",
            "feat(payments): add charge and refund handling",
        ]
        # Caller untouched, scratch worktree + branch cleaned up.
        assert _git(["branch", "--show-current"], cwd=ws).stdout.strip() == "develop"
        assert not _git(
            ["branch", "--list", "feature/payments-optimize"], cwd=ws
        ).stdout.strip()
        # The terminal summarize node reports the documented demo outcome and
        # consumes the run-state file (left in place by cleanup-side-branch).
        assert "6 commits -> 2 commits" in summary
        assert "feature/payments" in summary
        assert "git push --force-with-lease origin feature/payments" in summary
        assert not _state_path(ws).exists()


class TestRouteApprovalScript:
    """route-approval.sh routes deterministically from .artalized/config.json.

    The approval decision is a config lookup, so it lives in a script node (not
    an agent_router node that would delegate the check to a non-deterministic LLM). The
    last stdout line is the branch key the pipeline's ``outputs.map`` routes on.
    """

    @staticmethod
    def _route(tmp_path: Path, config: object | None) -> str:
        """Run route-approval.sh with an optional config.json; return its route."""
        (tmp_path / ".artalized").mkdir(parents=True, exist_ok=True)
        if config is not None:
            (tmp_path / ".artalized" / "config.json").write_text(json.dumps(config))
        result = _run(
            ["bash", _script("route-approval.sh")],
            cwd=tmp_path,
            input_text="upstream output that must be ignored",
        )
        return result.stdout.strip().splitlines()[-1]

    def test_approval_required_true_routes_approval_needed(self, tmp_path):
        assert self._route(tmp_path, {"optimize_approval_required": True}) == (
            "approval-needed"
        )

    def test_approval_required_false_routes_auto(self, tmp_path):
        assert self._route(tmp_path, {"optimize_approval_required": False}) == "auto"

    def test_key_absent_routes_auto(self, tmp_path):
        assert self._route(tmp_path, {"mainline_branch": "master"}) == "auto"

    def test_no_config_file_routes_auto(self, tmp_path):
        assert self._route(tmp_path, None) == "auto"

    def test_malformed_config_routes_auto(self, tmp_path):
        (tmp_path / ".artalized").mkdir(parents=True, exist_ok=True)
        (tmp_path / ".artalized" / "config.json").write_text("{ not valid json")
        result = _run(
            ["bash", _script("route-approval.sh")],
            cwd=tmp_path,
            input_text="",
        )
        assert result.stdout.strip().splitlines()[-1] == "auto"
