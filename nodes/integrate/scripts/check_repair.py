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

"""Check what the agent did, and keep it only when every check holds.

A result that fails gets one more attempt; then the branch is set aside. An agent
whose first answer states no change has declined: the branch is set aside at once.
"""

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import integration
import integration_merge
import integration_repair
import pipeline_ops

_ATTEMPTS = 2


def _markers(revision: str, path: str) -> int:
    completed = pipeline_ops.git_status("show", f"{revision}:{path}")
    if completed.returncode != 0:
        return 0
    return sum(line.startswith(("<<<<<<< ", ">>>>>>> ")) for line in completed.stdout.splitlines())


def _problems(
    pending: dict[str, Any],
    sha: str,
    worktree: Path,
    tree: str,
    changes: integration_repair.Changes,
) -> list[str]:
    """Return what is wrong with the agent's tree, the tests apart."""
    problems = []
    head = pipeline_ops.git("rev-parse", "HEAD", directory=worktree).strip()
    if head != pending["head"]:
        problems.append("HEAD was moved")
    touched = set(integration.changed_files(pending["tree"], tree))
    for path in sorted(touched | set(pending["conflicts"])):
        if _markers(tree, path) > max(_markers(pending["pre"], path), _markers(sha, path)):
            problems.append(f"conflict markers remain in {path}")
    if tree == pipeline_ops.git("rev-parse", f"{pending['pre']}^{{tree}}").strip():
        problems.append("the result drops everything the branch changes")
    return problems + changes.lost_tests(tree)


def _one_sided(pending: dict[str, Any], tree: str) -> str:
    """Name the conflicted files whose result is the version from before the merge."""
    conflicts = pending["conflicts"]
    changed = set(integration.changed_files(pending["pre"], tree))
    ignored = [path for path in conflicts if path not in changed]
    if not ignored:
        return ""
    return (
        f". {', '.join(ignored)} is as it was before the merge: the branch's change "
        "to it is not in the result"
    )


def _declined(pending: dict[str, Any], summary: str) -> str:
    """Return why the branch is set aside, in the agent's own words."""
    words = " ".join(summary.split()) or "it gave no reason"
    return f"{pending['reason']}, and the agent declined to repair it: {words}"


def _note(payload: dict[str, Any]) -> str:
    """Return the agent's own words about the merge, for the person who has to finish it."""
    note = " ".join(str(payload.get("summary") or "").split())
    return f'. The agent wrote: "{note}"' if note else ""


def main() -> None:
    payload = pipeline_ops.read_payload()
    verdict = "done"
    try:
        state = integration.load_state(payload)
        pending = state["pending"]
        name = pending["name"]
        sha = state["branches"][name]["sha"]
        worktree = Path(state["worktree"])
        base = integration.merge_base(pending["pre"], sha)
        side_files = set(integration.changed_files(base, pending["pre"])) | set(
            integration.changed_files(base, sha)
        )
        changes = integration_repair.Changes(state, base, side_files)
        if integration.ensure_worktree(state):
            integration_merge.restore_pending(state)
        with integration.removing_worktree_on_failure(worktree, state["head"]):
            declined = integration_repair.states_no_change(payload)
            summary = str(payload.get("summary") or "")
            pending["attempts"] += 1
            # On a later attempt, no change means that what is already there stands.
            if declined and pending["attempts"] == 1:
                problems = ["the agent stated no change"]
                integration.reset(worktree, pending["pre"])
                integration_merge.set_aside(
                    state,
                    name,
                    _declined(pending, summary),
                    pending.get("results"),
                    output=pending["output"],
                )
            else:
                problems = changes.apply(payload)
                pipeline_ops.git("add", "-A", directory=worktree)
                tree = pipeline_ops.git("write-tree", directory=worktree).strip()
                problems += _problems(pending, sha, worktree, tree, changes)
                if not problems:
                    files = side_files | set(integration.changed_files(pending["pre"], tree))
                    results, failing = integration_merge.test(state, sorted(files), worktree)
                    # Kept in the state: a later attempt may end without a test run.
                    pending["results"] = results
                    if failing:
                        problems = [integration_merge.failure_text(failing)]
                        pending["output"] = problems[0]
                results = pending.get("results", [])
                # The user's diff settings must not make the report's diff unreadable.
                diff = pipeline_ops.git(
                    "diff", "--no-ext-diff", "--no-textconv", "--no-color", pending["tree"], tree
                )
                if not problems:
                    reason = pending["reason"] + _one_sided(pending, tree)
                    integration_merge.commit_repair(state, name, worktree)
                    integration_merge.accept(
                        state,
                        name,
                        integration.ASSISTED,
                        results,
                        reason,
                        diff,
                        pending["output"],
                    )
                    changed = set(integration.changed_files(pending["tree"], tree))
                    state["records"][name].update(changes.repaired_test_files(changed))
                elif pending["attempts"] < _ATTEMPTS:
                    verdict = "retry"
                    with Path(pending["briefing"]).open("a") as briefing:
                        briefing.write(
                            "\n## Your previous result was rejected\n\n"
                            + "\n".join(problems)
                            + "\n"
                        )
                else:
                    integration.reset(worktree, pending["pre"])
                    failed = "; ".join(problem.splitlines()[0] for problem in problems)
                    reason = (
                        _declined(pending, summary)
                        if declined
                        else f"{pending['reason']}, and the agent's repair failed its checks "
                        f"twice: {failed}{_note(payload)}"
                    )
                    integration_merge.set_aside(
                        state, name, reason, results, diff, pending["output"]
                    )
        integration.save_state(state)
    except pipeline_ops.PlanError as error:
        pipeline_ops.fail(f"integrate: {error}")
        return
    print(f"{name}: {verdict}" + "".join(f"\n- {problem}" for problem in problems))
    integration.write_outputs(verdict=verdict)


if __name__ == "__main__":
    main()
