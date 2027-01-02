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

"""Apply what the repair agent answered.

The agent has no tool that writes: it states its changes, and only those that the
rules allow reach the integration worktree.
"""

import json
import re
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

import integration_protected
import pipeline_ops

_TEST_NAME = re.compile(
    r"\bdef (test\w*)|\bfunc (Test\w*)|\bfn (\w+)\s*\("
    r"|\b(?:it|test|testWidgets)\(\s*[\"'`]([^\"'`\n]+)"
)
_DISABLED = re.compile(r"\bskip|xfail|@Disabled|@Ignore|#\[ignore|\.only\(")


def _entries(value: Any) -> list[Any]:
    """Return a list output, which may arrive as the list or as its JSON text."""
    if isinstance(value, str):
        value = json.loads(value) if value.strip() else []
    return value or []


def states_no_change(answer: dict[str, Any]) -> bool:
    """Whether the answer declines: no edit, no file to write and none to remove."""
    try:
        stated = _entries(answer.get("edits")) or _entries(answer.get("write"))
    except ValueError:
        return False
    return not stated and not str(answer.get("remove_files") or "").strip()


def _names(content: str) -> set[str]:
    return {next(filter(None, groups)) for groups in _TEST_NAME.findall(content)}


class Changes:
    """The changes of one repair attempt, checked against what the agent may touch."""

    def __init__(self, state: dict[str, Any], base: str, side_files: set[str]):
        pending = state["pending"]
        self.pre = pending["pre"]
        self.sha = state["branches"][pending["name"]]["sha"]
        self.base = base
        self.worktree = Path(state["worktree"])
        self.conflicts = set(pending["conflicts"])
        self.allowed = side_files | self.conflicts
        self.commands = integration_protected.command_files([self.pre, self.sha], state["tests"])

    def apply(self, answer: dict[str, Any]) -> list[str]:
        """Carry out the answer's changes; return why any of them was refused."""
        problems: list[str] = []
        try:
            for edit in _entries(answer.get("edits")):
                problems += self._edit(str(edit["path"]), str(edit["old"]), str(edit["new"]))
            for written in _entries(answer.get("write")):
                problems += self._write(str(written["path"]), str(written["content"]))
            for path in str(answer.get("remove_files") or "").split("\n"):
                if path.strip():
                    problems += self._remove(path.strip())
        except (KeyError, TypeError, ValueError):
            problems.append("the changes in your answer are not in the required form")
        return problems

    def _refusal(self, path: str) -> str:
        parts = PurePosixPath(path).parts
        target = self.worktree / path
        links = [self.worktree.joinpath(*parts[: n + 1]).is_symlink() for n in range(len(parts))]
        if PurePosixPath(path).is_absolute() or ".." in parts or ".git" in parts or any(links):
            return f"{path} is not a plain file of the integration worktree"
        if str(PurePosixPath(path)) != path or target.is_dir():
            return f"{path} is not a plain file of the integration worktree"
        if path in self.commands or path.startswith(".artalized/"):
            return f"the agent may not change a file that defines what the tests run: {path}"
        if integration_protected.is_test_path(path) and path not in self.conflicts:
            return f"the agent may not change a test file that did not conflict: {path}"
        if path not in self.allowed:
            return f"neither side changed {path}, so it may not be touched"
        return ""

    def _edit(self, path: str, old: str, new: str) -> list[str]:
        refusal = self._refusal(path)
        if refusal:
            return [refusal]
        target = self.worktree / path
        content = target.read_bytes().decode("utf-8", "surrogateescape") if target.is_file() else ""
        if not old or content.count(old) != 1:
            return [f"an edit of {path} does not match exactly one place"]
        target.write_bytes(content.replace(old, new).encode("utf-8", "surrogateescape"))
        return []

    def _write(self, path: str, content: str) -> list[str]:
        refusal = self._refusal(path)
        if refusal:
            return [refusal]
        target = self.worktree / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8", "surrogateescape"))
        return []

    def _remove(self, path: str) -> list[str]:
        refusal = self._refusal(path)
        if not refusal and path in self.conflicts:
            refusal = f"a conflicted file may not be removed: {path}"
        if refusal:
            return [refusal]
        (self.worktree / path).unlink(missing_ok=True)
        return []

    def repaired_test_files(self, changed: set[str]) -> dict[str, list[str]]:
        """Name the conflicted test files in *changed*, apart by what ``lost_tests`` can check.

        It compares test names, so it checks nothing in a file where neither side has one
        that it recognizes.
        """
        checked: list[str] = []
        unrecognized: list[str] = []
        for path in sorted(filter(integration_protected.is_test_path, self.conflicts & changed)):
            sides = (
                pipeline_ops.git_status("show", f"{revision}:{path}").stdout
                for revision in (self.pre, self.sha)
            )
            (checked if any(map(_names, sides)) else unrecognized).append(path)
        return {"names_checked": checked, "names_unrecognized": unrecognized}

    def lost_tests(self, tree: str) -> list[str]:
        """Return the conflicted test files whose result holds less than the two sides."""
        problems = []
        for path in sorted(filter(integration_protected.is_test_path, self.conflicts)):
            base, ours, theirs, result = (
                pipeline_ops.git_status("show", f"{revision}:{path}").stdout
                for revision in (self.base, self.pre, self.sha, tree)
            )
            # A test that one side deleted or renamed may go.
            dropped = (_names(base) - _names(ours)) | (_names(base) - _names(theirs))
            lost = (_names(ours) | _names(theirs)) - dropped - _names(result)
            disabled = [Counter(_DISABLED.findall(text)).total() for text in (ours, theirs, result)]
            if not result.strip():
                problems.append(f"the test file {path} was emptied")
            elif lost:
                problems.append(f"tests were lost from {path}: {', '.join(sorted(lost))}")
            elif disabled[2] > max(disabled[:2]):
                problems.append(f"tests were disabled in {path}")
        return problems
