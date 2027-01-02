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

"""The final report of an integration. It names no time and no new commit of its own."""

from typing import Any

import integration
import integration_protected
import integration_tests

# The README quotes both.
ASSERTIONS_NOT_COMPARED = "their assertions are not compared"
NOTHING_COMPARED = "neither the tests nor their assertions were compared"


def _flags(state: dict[str, Any], name: str) -> list[str]:
    """Name what the branch changes in the way it is judged."""
    branch = state["branches"][name]
    files = set(branch["files"])
    commands = integration_protected.command_files(
        [state["target_sha"], branch["sha"]], state["tests"]
    )
    flags = []
    if integration_tests.LIST_PATH in files:
        flags.append("It changes the test list; that takes effect from the next run.")
    defining = sorted(files & commands - {integration_tests.LIST_PATH})
    if defining:
        flags.append(f"It changes files that define what the tests run: {', '.join(defining)}")
    return flags + _test_file_flags(state["target_sha"], branch["sha"], files)


def _test_file_flags(target_sha: str, sha: str, files: set[str]) -> list[str]:
    """Name the test files the branch adds apart from those that were there before."""
    tests = {path for path in files if integration_protected.is_test_path(path)}
    if not tests:
        return []
    existing = integration.tree_files(integration.merge_base(target_sha, sha))
    listed = (("adds", tests - existing), ("changes", tests & existing))
    return [f"It {verb} test files: {', '.join(sorted(paths))}" for verb, paths in listed if paths]


def _tests_line(record: dict[str, Any]) -> str:
    """Return what ran on the merge; a branch that is set aside untested was never merged."""
    untested = record["outcome"] == integration.SET_ASIDE and not record["tests"]
    tests = "not merged" if untested else integration_tests.statuses(record["tests"])
    return f"Tests after this merge: {tests}"


def _assertions_lines(record: dict[str, Any]) -> list[str]:
    """Say, for a repair that is kept, what the check of a repaired test file leaves open."""
    if record["outcome"] == integration.SET_ASIDE:
        return []
    findings = (
        (
            "names_checked",
            f"only recognized test names were checked, and {ASSERTIONS_NOT_COMPARED}",
        ),
        ("names_unrecognized", f"no test names were recognized, so {NOTHING_COMPARED}"),
    )
    # A record written by an older version of the pack has neither list.
    return [
        f"In {', '.join(record[key])} {finding}: read this diff."
        for key, finding in findings
        if record.get(key)
    ]


def _branch_section(name: str, record: dict[str, Any], flags: list[str]) -> list[str]:
    lines = [f"### {name}: {record['outcome']}"]
    if record["reason"]:
        lines.append(f"Why: {record['reason']}")
    lines.append(_tests_line(record))
    lines += flags
    if record["output"]:
        lines.append("Failing test output:")
        lines.append(f"~~~~text\n{record['output'].rstrip()}\n~~~~")
    if record["diff"]:
        kept = (
            "discarded" if record["outcome"] == integration.SET_ASIDE else "included in the result"
        )
        lines.append(f"Changes made by the agent ({kept}):")
        lines += _assertions_lines(record)
        lines.append(f"```diff\n{record['diff'].rstrip()}\n```")
    return lines


def render(state: dict[str, Any]) -> str:
    lines = [f"# Integration into {state['target']}", "", "## Branches"]
    for name in state["order"]:
        lines.append("")
        lines += _branch_section(name, state["records"][name], _flags(state, name))
    lines += ["", "## Tests on the target before the integration"]
    lines.append(integration_tests.statuses(state["baseline"]))
    for result in state["baseline"]:
        if result["status"] != integration_tests.PASSED:
            lines.append(
                f"'{result['name']}' was failing before the integration "
                "and was not held against a branch."
            )
    lines += ["", "## Tests on the final result", integration_tests.statuses(state["final"])]
    failing = [
        result["name"] for result in state["final"] if result["status"] != integration_tests.PASSED
    ]
    lines += ["", "## Result"]
    if failing:
        lines.append(
            f"Not offered for approval: failing on the final result: {', '.join(failing)}. "
            f"The result is kept on '{state['integration_branch']}'."
        )
    elif state["integration_head"] == state["target_sha"]:
        lines.append(f"Nothing to integrate; '{state['target']}' stays as it is.")
    else:
        lines.append(f"The result is on '{state['integration_branch']}'.")
    return "\n".join(lines)
