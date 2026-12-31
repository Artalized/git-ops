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

"""A real git repository with a known topology and known divergence.

Nothing about git is mocked: the adapter under test runs its real plumbing
against a repository built here, so the invocations, the ref layout and the
ahead/behind arithmetic are the ones that run in a workspace.

The shape mirrors the topology the packaged rules describe:

    master
      +-- develop
      |     +-- milestone/v2-auth
      |           +-- task/login-form
      +-- release/1.5
"""

import subprocess
from pathlib import Path


def git(repository: Path | str, *arguments: str) -> None:
    """Run one git command in *repository*, failing loudly."""
    subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )


def commit(repository: Path | str, message: str) -> None:
    """Add one commit carrying *message* to the checked-out branch."""
    marker = Path(repository) / "history.txt"
    with marker.open("a", encoding="utf-8") as handle:
        handle.write(f"{message}\n")
    git(repository, "add", "history.txt")
    git(repository, "commit", "--quiet", "--message", message)


def commit_file(repository: Path | str, name: str, message: str) -> None:
    """Add one commit touching only *name*, so it cannot conflict elsewhere."""
    marker = Path(repository) / name
    with marker.open("a", encoding="utf-8") as handle:
        handle.write(f"{message}\n")
    git(repository, "add", name)
    git(repository, "commit", "--quiet", "--message", message)


def add_clean_task(repository: Path | str, name: str = "task/clean-widget") -> str:
    """Branch a task off the milestone that merges into it without conflicting.

    The write-path tests need both cases against one repository: `task/login-form`
    already conflicts with its milestone because both moved the same file, and
    this one deliberately does not. The milestone then moves on in a file the
    task never touches, so the task is both ahead and behind with nothing to
    conflict over -- the shape an autonomous integrate and an autonomous update
    are each exercised against.
    """
    git(repository, "checkout", "--quiet", "-b", name, "milestone/v2-auth")
    commit_file(repository, "widget.txt", "Widget scaffold")
    commit_file(repository, "widget.txt", "Widget states")
    git(repository, "checkout", "--quiet", "milestone/v2-auth")
    commit_file(repository, "milestone.txt", "Milestone notes")
    git(repository, "checkout", "--quiet", "master")
    return name


def build(repository: Path | str) -> Path:
    """Create the fixture repository at *repository* and return its path."""
    repository = Path(repository)
    repository.mkdir(parents=True, exist_ok=True)
    git(repository, "init", "--quiet", "--initial-branch=master")
    git(repository, "config", "user.email", "fixture@artalized.test")
    git(repository, "config", "user.name", "Fixture Author")

    commit(repository, "Initial commit")

    git(repository, "checkout", "--quiet", "-b", "develop")
    commit(repository, "Wire feature flags service")
    commit(repository, "Shared toast component")

    git(repository, "checkout", "--quiet", "-b", "milestone/v2-auth")
    commit(repository, "Session store abstraction")
    commit(repository, "Auth error taxonomy")

    git(repository, "checkout", "--quiet", "-b", "task/login-form")
    commit(repository, "Inline validation states")
    commit(repository, "Password reveal toggle")
    commit(repository, "Accessibility labels")

    # The milestone moves on after the task branched, so the task is behind it.
    git(repository, "checkout", "--quiet", "milestone/v2-auth")
    commit(repository, "Login rate limiting")

    git(repository, "checkout", "--quiet", "master")
    git(repository, "checkout", "--quiet", "-b", "release/1.5")
    commit(repository, "Cut 1.5 RC")

    git(repository, "checkout", "--quiet", "master")
    return repository
