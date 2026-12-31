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

"""The project's test list: where it comes from, which entries run, and how.

A command is read from a commit or derived from the project's standard files by
fixed rules. No agent has a say in it.
"""

import json
import os
import re
import signal
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any

import pipeline_ops

LIST_PATH = ".artalized/integrate.json"

PASSED = "passed"
FAILED = "failed"
TIMEOUT = "timeout"

_DEFAULT_TIMEOUT_SECONDS = 900
_COMMAND_NOT_FOUND = 127
_TAIL_CHARACTERS = 4000
# Variables that would point a test at the run or at another repository.
_WITHHELD_PREFIXES = ("ARTALIZED_", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")


class CommandNotFound(pipeline_ops.PlanError):
    """A test command that the host cannot run; no branch is at fault."""


def _file_at(commit: str, path: str) -> str | None:
    completed = pipeline_ops.git_status("show", f"{commit}:{path}")
    return completed.stdout if completed.returncode == 0 else None


def committed_list(commit: str, path: str = LIST_PATH) -> list[dict[str, Any]] | None:
    """Return the entries the list in *commit* declares, or None without a list."""
    text = _file_at(commit, path)
    if text is None:
        return None
    try:
        entries = json.loads(text)["tests"]
        if not isinstance(entries, list) or not entries:
            raise ValueError("'tests' must be a non-empty list")
        names = [_validated(entry)["name"] for entry in entries]
        if len(set(names)) != len(names):
            raise ValueError("two entries share a name")
    except (ValueError, KeyError, TypeError) as error:
        raise pipeline_ops.PlanError(f"{path} is not a valid test list: {error}") from None
    return entries


def _validated(entry: dict[str, Any]) -> dict[str, Any]:
    for key in ("name", "command"):
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            raise ValueError(f"every entry needs a '{key}'")
    paths = entry.get("paths", [])
    if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
        raise ValueError(f"'paths' of '{entry['name']}' must be a list of strings")
    limit = entry.get("timeout_seconds", _DEFAULT_TIMEOUT_SECONDS)
    if not isinstance(limit, (int, float)) or limit <= 0:
        raise ValueError(f"'timeout_seconds' of '{entry['name']}' must be a positive number")
    return entry


def detected_list(commit: str) -> list[dict[str, Any]]:
    """Return the test commands that the standard files at the root of *commit* name."""
    detectors = (
        ("Makefile", _makefile_command),
        ("package.json", _package_command),
        ("pyproject.toml", _pyproject_command),
        ("Cargo.toml", lambda commit, text: "cargo test"),
        ("go.mod", lambda commit, text: "go test ./..."),
        ("pubspec.yaml", _pubspec_command),
    )
    entries = []
    for filename, command_of in detectors:
        text = _file_at(commit, filename)
        command = None if text is None else command_of(commit, text)
        if command:
            entries.append({"name": filename, "command": command})
    return entries


def _makefile_command(commit: str, text: str) -> str | None:
    return "make test" if re.search(r"^test\s*:(?!=)", text, re.MULTILINE) else None


def _package_command(commit: str, text: str) -> str | None:
    try:
        script = json.loads(text).get("scripts", {}).get("test")
    except (ValueError, AttributeError):
        return None
    # `npm init` writes a test script that only fails.
    return "npm test" if script and "no test specified" not in script else None


def _pyproject_command(commit: str, text: str) -> str | None:
    try:
        project = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    if "pytest" not in project.get("tool", {}) and not re.search(r"[\"']pytest\b", text):
        return None
    return "uv run pytest" if _file_at(commit, "uv.lock") is not None else "pytest"


def _pubspec_command(commit: str, text: str) -> str:
    return "flutter test" if re.search(r"^\s*flutter\s*:", text, re.MULTILINE) else "dart test"


def _pattern(glob: str) -> re.Pattern[str]:
    """Return the expression for a path glob; a directory also covers what is below it."""
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", glob.rstrip("/"))
    translated = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    body = "".join(translated.get(part, re.escape(part)) for part in parts)
    return re.compile(f"{body}(?:/.*)?")


def matching(entries: list[dict[str, Any]], files: list[str]) -> list[dict[str, Any]]:
    """Return the entries that a change to *files* calls for."""
    return [
        entry
        for entry in entries
        if not entry.get("paths")
        or any(_pattern(glob).fullmatch(path) for glob in entry["paths"] for path in files)
    ]


def run(entry: dict[str, Any], directory: Path) -> dict[str, str]:
    """Run one entry in *directory* and return its name, status and output tail."""
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith(_WITHHELD_PREFIXES)
    }
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(
            entry["command"],
            shell=True,
            cwd=directory,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            returncode = process.wait(entry.get("timeout_seconds", _DEFAULT_TIMEOUT_SECONDS))
            status = PASSED if returncode == 0 else FAILED
        except subprocess.TimeoutExpired:
            returncode, status = None, TIMEOUT
        # Whatever the command left running ends with it.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        log.seek(0)
        tail = log.read().decode("utf-8", errors="replace")[-_TAIL_CHARACTERS:]
    if returncode == _COMMAND_NOT_FOUND:
        raise CommandNotFound(
            f"test entry '{entry['name']}': command not found in `{entry['command']}`:\n{tail}\n"
            "Install it, or, when the tool is in your home folder, run "
            "`artalized project tools approve` so that the project's steps can reach it."
        )
    return {"name": entry["name"], "status": status, "tail": tail}


def run_all(entries: list[dict[str, Any]], directory: Path) -> list[dict[str, str]]:
    return [run(entry, directory) for entry in entries]


def statuses(results: list[dict[str, str]]) -> str:
    """Return the results in one line, for a report."""
    return (
        ", ".join(f"{result['name']}: {result['status']}" for result in results) or "none matched"
    )
