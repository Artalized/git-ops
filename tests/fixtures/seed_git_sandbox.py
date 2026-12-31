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

"""Seed the demo workspace's sandbox git repository with optimizable history.

The demo workspace doubles as a sandbox git repository that the git-ops
``rebase`` / ``optimize`` pipelines operate on. For the demo to satisfy
the TRD's "Demo Is the Living Reference" rule, that sandbox must carry real,
sub-optimal history worth optimizing — otherwise ``check-preconditions.sh``
fails ``Nothing to optimize.`` for every source/target combination and the
optimize pipeline cannot run end-to-end (bug-005).

This script builds a realistic branch topology rooted at ``main``:

    main        — mainline base
    develop     — integration branch (the optimize TARGET)
    feature/login, hotfix/crash, release/1.4 — siblings off develop (filler so
                  the launcher branch picker has realistic options)
    feature/payments — the designated RUNNABLE SOURCE: several messy,
                  fixup-style commits ahead of develop that the
                  agent_analyze_plan node can squash/reword into clean
                  Conventional Commits.

The optimize node scripts (arch-002 redesign) resolve the target against a
local branch when no ``origin`` remote exists, so no remote is required — the
sandbox is intentionally local-only, mirroring a fresh clone-less workspace.

Idempotent: re-running on an already-seeded sandbox is a no-op (detected by the
presence of the ``feature/payments`` branch carrying commits ahead of develop).
Usage:

    seed_git_sandbox.py <workspace_dir>
"""

import subprocess
import sys
from pathlib import Path

# The designated demo source -> target combo a clean optimize run exercises.
SOURCE_BRANCH = "feature/payments"
TARGET_BRANCH = "develop"

_FILLER_BRANCHES = ["feature/login", "hotfix/crash", "release/1.4"]

_AUTHOR_ENV = {
    "GIT_AUTHOR_NAME": "Demo Bot",
    "GIT_AUTHOR_EMAIL": "demo@artalized.local",
    "GIT_COMMITTER_NAME": "Demo Bot",
    "GIT_COMMITTER_EMAIL": "demo@artalized.local",
}

# The messy source-branch history. Each entry is (commit_message, {path: text}).
# Deliberately sub-optimal: tiny fixup commits, a typo-fix, a WIP commit — the
# kind of history optimize squashes into a couple of clean commits.
_SOURCE_COMMITS = [
    ("wip: start payments module", {"payments.py": "def charge():\n    pass\n"}),
    ("fix typo", {"payments.py": "def charge(amount):\n    pass\n"}),
    (
        "add refund helper",
        {"refund.py": "def refund(amount):\n    return amount\n"},
    ),
    (
        "oops forgot import",
        {"payments.py": "import refund\n\ndef charge(amount):\n    pass\n"},
    ),
    (
        "add payments tests",
        {"test_payments.py": "def test_charge():\n    assert True\n"},
    ),
    ("fixup: tidy test", {"test_payments.py": "def test_charge():\n    assert 1 == 1\n"}),
]


def _git(args: list[str], cwd: Path, env: dict[str, str]) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return result.stdout


def _git_env() -> dict[str, str]:
    import os

    env = os.environ.copy()
    env.update(_AUTHOR_ENV)
    return env


def _branch_exists(branch: str, cwd: Path, env: dict[str, str]) -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=env,
    )
    return result.returncode == 0


def _commits_ahead(source: str, target: str, cwd: Path, env: dict[str, str]) -> int:
    out = _git(["rev-list", "--count", f"{target}..{source}"], cwd=cwd, env=env)
    return int(out.strip() or "0")


def seed_sandbox(workspace: Path) -> None:
    """Build the optimizable sandbox history in ``workspace`` (idempotent)."""
    env = _git_env()

    if not (workspace / ".git").exists():
        _git(["init"], cwd=workspace, env=env)
    _git(["config", "user.name", _AUTHOR_ENV["GIT_AUTHOR_NAME"]], cwd=workspace, env=env)
    _git(["config", "user.email", _AUTHOR_ENV["GIT_AUTHOR_EMAIL"]], cwd=workspace, env=env)

    # Already seeded: feature/payments is ahead of develop. Nothing to do.
    if (
        _branch_exists(SOURCE_BRANCH, workspace, env)
        and _branch_exists(TARGET_BRANCH, workspace, env)
        and _commits_ahead(SOURCE_BRANCH, TARGET_BRANCH, workspace, env) > 0
    ):
        print(
            f"Sandbox already seeded: {SOURCE_BRANCH} is "
            f"{_commits_ahead(SOURCE_BRANCH, TARGET_BRANCH, workspace, env)} "
            f"commit(s) ahead of {TARGET_BRANCH}."
        )
        return

    # Mainline base commit (only when the repo has no commits yet).
    has_head = (
        subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            env=env,
        ).returncode
        == 0
    )
    if not has_head:
        (workspace / "README.demo").write_text(
            "Artalized demo sandbox repository.\n"
        )
        _git(["add", "README.demo"], cwd=workspace, env=env)
        # Track a .gitignore (written by demo/setup.sh) so the framework/demo
        # scaffolding stays out of the seeded branches' working-tree status.
        if (workspace / ".gitignore").exists():
            _git(["add", ".gitignore"], cwd=workspace, env=env)
        _git(["commit", "-m", "chore: demo workspace base"], cwd=workspace, env=env)

    # Normalise the mainline branch name to `main`.
    _git(["branch", "-M", "main"], cwd=workspace, env=env)

    # `develop` is the integration branch / optimize target. Create it off
    # main if absent.
    if not _branch_exists(TARGET_BRANCH, workspace, env):
        _git(["branch", TARGET_BRANCH, "main"], cwd=workspace, env=env)

    # Filler sibling branches off develop so the launcher branch picker has
    # realistic options. These carry no optimizable history by design.
    for branch in _FILLER_BRANCHES:
        if not _branch_exists(branch, workspace, env):
            _git(["branch", branch, TARGET_BRANCH], cwd=workspace, env=env)

    # The designated runnable source: branch off develop and stack the messy
    # commits so it is several commits ahead of develop.
    _git(["checkout", "-B", SOURCE_BRANCH, TARGET_BRANCH], cwd=workspace, env=env)
    for message, files in _SOURCE_COMMITS:
        for rel_path, text in files.items():
            (workspace / rel_path).write_text(text)
            _git(["add", rel_path], cwd=workspace, env=env)
        _git(["commit", "-m", message], cwd=workspace, env=env)

    # Leave the working tree on develop so the caller's checkout is NOT the
    # source branch — exercising the arch-002 "caller stands on an unrelated
    # branch" scratch-worktree path on a demo run.
    _git(["checkout", TARGET_BRANCH], cwd=workspace, env=env)

    ahead = _commits_ahead(SOURCE_BRANCH, TARGET_BRANCH, workspace, env)
    print(
        f"Seeded sandbox: {SOURCE_BRANCH} is {ahead} commit(s) ahead of "
        f"{TARGET_BRANCH} (working tree on {TARGET_BRANCH})."
    )


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Usage: seed_git_sandbox.py <workspace_dir>", file=sys.stderr)
        return 1
    workspace = Path(argv[1]).expanduser().resolve()
    if not workspace.is_dir():
        print(f"ERROR: workspace directory not found: {workspace}", file=sys.stderr)
        return 1
    seed_sandbox(workspace)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
