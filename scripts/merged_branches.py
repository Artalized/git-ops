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

"""Which branches are finished, and which of those have to stay anyway.

The graph marks merged branches with these rules, and the `clean-up` pipeline
applies them again before it deletes one.
"""

from typing import Any

from branch_topology import (
    GitError,
    GitSource,
    classify_types,
    non_empty_lines,
    read_branches,
    resolve_parent,
)
from landed_work import is_landed

# `requirements` is where the requirements workflow of Artalized keeps
# committing, however often it is merged.
_LONG_LIVED = ("requirements",)


# How a parent holds the work of a branch.
SQUASHED = "squashed"
MERGE_COMMIT = "merge commit"
NO_MERGE_COMMIT = "no merge commit"
NOT_MERGED = "not merged"


def is_merged(source: GitSource, branch: dict[str, Any], parent: str) -> bool:
    """Return whether *parent* took the work of *branch*, by a squash or a merge commit."""
    return merge_state(source, branch, parent) in (SQUASHED, MERGE_COMMIT)


def merge_state(source: GitSource, branch: dict[str, Any], parent: str) -> str:
    """Return how *parent* holds the work of *branch*, by the strategy of its type.

    A type without a strategy, the trunk, is never merged.
    """
    strategy = branch.get("strategy")
    if strategy is None:
        return NOT_MERGED
    if strategy == "squash":
        landed = is_landed(source, f"refs/heads/{branch['name']}", f"refs/heads/{parent}")
        return SQUASHED if landed else NOT_MERGED
    return _merge_commit_state(source, branch["name"], parent)


def _merge_commit_state(source: GitSource, name: str, parent: str) -> str:
    """Return whether *parent* took *name* with a merge commit.

    The tip has to be in the parent and beside its first-parent history, where a
    merge commit leaves it. The tip of a fast-forwarded branch is on that
    history, and so is the tip of a new branch made there. A new branch made at
    a commit that came in through a merge counts as merged, and so does a branch
    whose merge commit was reverted: the parent's history has all their commits.
    What git cannot answer is not merged.
    """
    try:
        tip = source.run("rev-parse", "--verify", f"refs/heads/{name}^{{commit}}").strip()
        if not source.succeeds("merge-base", "--is-ancestor", tip, f"refs/heads/{parent}"):
            return NOT_MERGED
        first_parents = _first_parent_history(source, f"refs/heads/{parent}")
    except GitError:
        return NOT_MERGED
    return NO_MERGE_COMMIT if tip in first_parents else MERGE_COMMIT


def branches_built_on(source: GitSource, configuration: dict[str, Any], name: str) -> list[str]:
    """Return the local branches whose parent is *name*."""
    branches = read_branches(source)
    classify_types(branches, configuration)
    return [
        branch["name"]
        for branch in branches
        if branch["name"] != name
        and resolve_parent(source, branch, branches, configuration) == name
    ]


def branches_with_work_on(
    source: GitSource, configuration: dict[str, Any], name: str, parent: str
) -> list[str]:
    """Return the local branches with unfinished work on top of the commits of *name*.

    The parent that the rules resolve for a branch can change once *name* is
    merged, so the history has to tell what was built on it. The own commits of
    *name* are those on its first-parent history and on that of no branch that
    others land in. A branch with work outside those branches builds on them when
    one of them is where that work starts, what it took in by a merge, or on its
    first-parent history.
    """
    references = non_empty_lines(source.run("for-each-ref", "--format=%(refname)", "refs/heads"))
    named = f"refs/heads/{name}"
    targets = [
        f"refs/heads/{target}"
        for target in {parent, *_landing_targets(configuration)}
        if f"refs/heads/{target}" in references
    ]
    own_commits = set(_first_parent_history(source, named))
    for target in targets:
        own_commits -= set(_first_parent_history(source, target))
    return [
        reference.removeprefix("refs/heads/")
        for reference in references
        if reference not in (named, *targets)
        and _builds_on(source, reference, own_commits, targets)
        and not is_landed(source, reference, f"refs/heads/{parent}")
    ]


def _first_parent_history(source: GitSource, reference: str) -> list[str]:
    return source.run("rev-list", "--first-parent", reference).split()


def _builds_on(source: GitSource, reference: str, commits: set[str], targets: list[str]) -> bool:
    """Return whether work of *reference* outside *targets* started from or took in *commits*."""
    boundary = _boundary_commits(source, reference, targets)
    if not boundary:
        return False
    return not commits.isdisjoint(boundary.union(_first_parent_history(source, reference)))


def _boundary_commits(source: GitSource, reference: str, targets: list[str]) -> set[str]:
    """Return the commits of *targets* that the other commits of *reference* sit on."""
    lines = source.run("rev-list", "--boundary", reference, "--not", *targets).split()
    return {line.removeprefix("-") for line in lines if line.startswith("-")}


def _landing_targets(configuration: dict[str, Any]) -> set[str]:
    """Return the branches that the rules name as one that others land in."""
    upstreams = [entry.get("upstream") for entry in configuration.get("types", [])]
    names = [rule.get("fallback") if isinstance(rule, dict) else rule for rule in upstreams]
    names += [*configuration.get("parents", {}).values(), configuration.get("root")]
    return {name for name in names if name}


def reasons_to_keep(source: GitSource, configuration: dict[str, Any]) -> dict[str, str]:
    """Return the branches that a clean-up leaves alone, each with the reason.

    A branch that is open somewhere may have work in progress that no commit
    shows, so it stays, also when that working tree looks clean.
    """
    reasons = dict.fromkeys(
        _landing_targets(configuration), "a branch that others land in by the rules"
    )
    reasons.update(dict.fromkeys(configuration.get("longLived", _LONG_LIVED), "long-lived"))
    path = ""
    for line in non_empty_lines(source.run("worktree", "list", "--porcelain")):
        key, _, value = line.partition(" ")
        if key == "worktree":
            path = value
        elif key == "branch":
            reasons[value.removeprefix("refs/heads/")] = f"open in {path}"
    return reasons
