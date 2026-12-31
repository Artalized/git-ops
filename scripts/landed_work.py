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

"""Whether a parent branch already holds the work of a squash branch.

A squash leaves the branch's own commits unreachable from the parent, so git
keeps counting them, and a client would offer to integrate or update a branch
that is finished. Nothing here writes to the repository.
"""

import os
import tempfile

from branch_topology import GitError, GitSource

_MERGE_CONFLICT = 1

# The same options on both sides of a comparison, whatever the user configured.
_PATCH_OPTIONS = (
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--no-color",
    "--no-prefix",
    "--unified=3",
)

# More files than this on a command line cost more than the answer is worth.
_MOST_FILES = 500

_COMMIT_MARK = "\x1e"


def is_landed(source: GitSource, branch: str, parent: str) -> bool:
    """Return whether *parent* already holds the work of *branch*.

    A merge that would change nothing answers it, and stops doing so when the
    squash is reverted. A conflict leaves it open: the parent may have changed
    the same lines after the squash, so its history has to tell.
    """
    try:
        merged_tree = _merged_tree(source, parent, branch)
        if merged_tree is None:
            landed = _is_in_history(source, branch, parent)
        else:
            landed = merged_tree == source.run("rev-parse", f"{parent}^{{tree}}").strip()
    except (GitError, UnicodeDecodeError):
        landed = False
    return landed


def _merged_tree(source: GitSource, target: str, branch: str) -> str | None:
    """Return the tree of merging *branch* into *target*, or None on a conflict.

    Raises on a git older than 2.38, which cannot answer. The tree goes to a
    scratch object store, because a query writes nothing to the repository.
    """
    objects = source.run("rev-parse", "--path-format=absolute", "--git-path", "objects")
    with tempfile.TemporaryDirectory(prefix="branch-ops-") as scratch:
        environment = {
            **os.environ,
            "GIT_OBJECT_DIRECTORY": scratch,
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects.strip(),
        }
        merged = source.invoke(
            "merge-tree", "--write-tree", target, branch, environment=environment
        )
    if merged.returncode == _MERGE_CONFLICT:
        return None
    if merged.returncode != 0:
        raise GitError(f"git merge-tree failed: {merged.stderr.strip()}")
    return merged.stdout.strip()


def _is_in_history(source: GitSource, branch: str, parent: str) -> bool:
    """Return whether a commit of *parent* made the whole change of *branch*.

    The newest commit that made or undid the change decides, so a reverted
    squash does not count and one that landed again does.
    """
    base = source.run("merge-base", parent, branch).strip()
    files = _comparable_files(source, base, branch)
    if not files:
        return False
    change = _essence(source.run("diff", *_PATCH_OPTIONS, base, branch, "--"))
    history = source.run(
        "--literal-pathspecs", "log", "--patch", f"--format=tformat:{_COMMIT_MARK}",
        *_PATCH_OPTIONS, f"{base}..{parent}", "--", *files,
    )
    patches = [_essence(patch) for patch in history.split(_COMMIT_MARK + "\n")[1:]]
    if change not in patches:
        return False
    since = patches[: patches.index(change)]
    return not since or _essence(
        source.run("diff", *_PATCH_OPTIONS, branch, base, "--")
    ) not in since


def _comparable_files(source: GitSource, base: str, branch: str) -> list[str]:
    """Return the files that *branch* changes, or none when a patch cannot tell.

    A patch does not show what changed in a binary file.
    """
    entries = source.run("diff", "--numstat", "--no-renames", "-z", base, branch, "--")
    files = []
    for entry in filter(None, entries.split("\0")):
        added, _, path = entry.split("\t", 2)
        if added == "-":
            return []
        files.append(path)
    return files if len(files) <= _MOST_FILES else []


def _essence(patch: str) -> list[str]:
    """Return the lines of *patch* that do not depend on where it was applied."""
    return [
        "@@" if line.startswith("@@") else line
        for line in patch.strip("\n").split("\n")
        if not line.startswith("index ")
    ]
