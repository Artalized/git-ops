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

"""How one branch's merge ends: kept, handed to the agent, or set aside."""

from pathlib import Path
from typing import Any

import integration
import integration_tests
import pipeline_ops

_BRIEFING_SECTION_CHARACTERS = 20000


def lacks_markers(worktree: Path, paths: list[str]) -> list[str]:
    """Return the conflicted paths that carry no markers to resolve.

    A binary file, a file one side changed and the other deleted or renamed, and the
    like leave one side's version in place: doing nothing would drop the other's.
    """
    unresolvable = []
    for path in paths:
        file = worktree / path
        content = file.read_bytes() if file.is_file() and not file.is_symlink() else b"\0"
        lines = content.splitlines()
        marked = all(
            any(line.startswith(marker) for line in lines) for marker in (b"<<<<<<< ", b">>>>>>> ")
        )
        if b"\0" in content or not marked:
            unresolvable.append(path)
    return unresolvable


def restore_pending(state: dict[str, Any]) -> None:
    """Rebuild the merge the agent was working on in a worktree that was opened again."""
    worktree, pending = Path(state["worktree"]), state["pending"]
    integration.reset(worktree, pending["head"])
    if pending["conflicts"]:
        pipeline_ops.git_status(
            "-c",
            "rerere.enabled=false",
            "merge",
            "--no-ff",
            "--no-commit",
            "--no-verify",
            state["branches"][pending["name"]]["sha"],
            directory=worktree,
        )
        pipeline_ops.git("read-tree", "--reset", "-u", pending["tree"], directory=worktree)


def unmerged(worktree: Path) -> list[str]:
    listing = pipeline_ops.git("diff", "--name-only", "--diff-filter=U", "-z", directory=worktree)
    return [path for path in listing.split("\0") if path]


def test(
    state: dict[str, Any], files: list[str], worktree: Path
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Run the entries that *files* call for; return all results and those that count as failed.

    An entry that failed before the integration is not held against a branch.
    """
    results = integration_tests.run_all(integration_tests.matching(state["tests"], files), worktree)
    integration.restore(worktree)
    failing = [
        result
        for result in results
        if result["status"] != integration_tests.PASSED and result["name"] in state["counted"]
    ]
    return results, failing


def failure_text(failing: list[dict[str, str]]) -> str:
    return "\n\n".join(
        f"test '{result['name']}': {result['status']}\n{result['tail']}" for result in failing
    )


def _record(
    state: dict[str, Any],
    name: str,
    outcome: str,
    reason: str,
    results: list[dict[str, str]],
    diff: str,
    output: str,
) -> None:
    worktree = Path(state["worktree"])
    # The last commit of the integration branch that an outcome vouches for.
    state["head"] = pipeline_ops.git("rev-parse", "HEAD", directory=worktree).strip()
    state["records"][name] = {
        "outcome": outcome,
        "reason": reason,
        "tests": [{"name": result["name"], "status": result["status"]} for result in results],
        "diff": diff,
        "output": output,
    }


def accept(
    state: dict[str, Any],
    name: str,
    outcome: str,
    results: list[dict[str, str]],
    reason: str = "",
    diff: str = "",
    output: str = "",
) -> None:
    """Keep the merge; an entry that passes now counts for the branches after it."""
    passed = {result["name"] for result in results if result["status"] == integration_tests.PASSED}
    state["counted"] = sorted(set(state["counted"]) | passed)
    _record(state, name, outcome, reason, results, diff, output)


def set_aside(
    state: dict[str, Any],
    name: str,
    reason: str,
    results: list[dict[str, str]] | None = None,
    diff: str = "",
    output: str = "",
) -> None:
    _record(state, name, integration.SET_ASIDE, reason, results or [], diff, output)


def commit_merge(state: dict[str, Any], name: str, worktree: Path) -> None:
    pipeline_ops.git(
        "commit",
        "--quiet",
        "--no-verify",
        "-m",
        f"Merge branch '{name}' into {state['target']}",
        directory=worktree,
    )


def commit_repair(state: dict[str, Any], name: str, worktree: Path) -> None:
    """Commit the agent's work as part of the merge, so no commit of it fails the tests."""
    if state["pending"]["conflicts"]:
        commit_merge(state, name, worktree)
    elif pipeline_ops.git_status("diff", "--cached", "--quiet", directory=worktree).returncode:
        pipeline_ops.git(
            "commit",
            "--amend",
            "--no-edit",
            "--quiet",
            "--no-verify",
            directory=worktree,
        )


def _log(commits: str) -> str:
    text = pipeline_ops.git("log", "--stat", "--format=### %s%n%n%b", commits)
    return text[:_BRIEFING_SECTION_CHARACTERS]


def hand_to_agent(
    state: dict[str, Any],
    name: str,
    pre: str,
    head: str,
    tree: str,
    conflicts: list[str],
    reason: str,
    failing_output: str,
) -> None:
    """Write what the agent needs, and what its result will be checked against."""
    worktree = Path(state["worktree"])
    base = integration.merge_base(pre, state["branches"][name]["sha"])
    if conflicts:
        problem = "Conflicting files:\n" + "\n".join(f"- {path}" for path in conflicts)
    else:
        problem = f"The merge is clean, but tests fail:\n\n{failing_output}"
    briefing = worktree.parent / f"{worktree.name}-briefing.md"
    theirs = _log(f"{base}..{state['branches'][name]['sha']}")
    ours = _log(f"{base}..{pre}")
    briefing.write_text(
        f"# Repair the merge of {name} into {state['target']}\n\n{problem}\n\n"
        f"## Commits of {name}\n\n{theirs}\n## Commits of the other side\n\n{ours}"
    )
    state["pending"] = {
        "name": name,
        "pre": pre,
        "head": head,
        "tree": tree,
        "conflicts": conflicts,
        "reason": reason,
        "output": failing_output,
        "briefing": str(briefing),
        "attempts": 0,
    }
