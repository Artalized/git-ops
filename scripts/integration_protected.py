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

"""The files that decide how a merge is judged.

A repair that could rewrite what a test command runs, or the tests themselves,
would pass by redefining success. An agent may change neither.
"""

import posixpath
import re
from typing import Any

import pipeline_ops

_TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|(_test|_spec|\.test|\.spec)\.[^/.]+$"
    r"|Tests?\.[^/.]+$"
)
# Files whose name alone says that they shape what a test command does.
_COMMAND_FILE = re.compile(
    r"^\.artalized/|(^|/)(makefile|Makefile|GNUmakefile|[^/]*\.mk|justfile|Justfile|Taskfile\.ya?ml"
    r"|package\.json|pyproject\.toml|setup\.py|setup\.cfg|tox\.ini|pytest\.ini|conftest\.py"
    r"|noxfile\.py|Cargo\.toml|build\.rs|go\.mod|pubspec\.yaml|CMakeLists\.txt"
    r"|[^/]*\.gradle(\.kts)?|\.mocharc[^/]*|(jest|vitest|karma|playwright)\.config\.[^/]+)$"
)
_SCRIPT_SUFFIXES = ("", ".sh", ".bash", ".mk", ".py", ".js", ".mjs", ".cjs", ".ts")
_SEPARATORS = re.compile(r"[\s;&|()<>=\"'`,\[\]{}]+")
_DIRECTORY = re.compile(r"(?:\bcd|\s-C|--prefix|--directory)[\s=]+([\w./-]+)")
_MODULE = re.compile(r"\s-m\s+([\w.]+)")


def is_test_path(path: str) -> bool:
    return _TEST_PATH.search(path) is not None


def _tree(commit: str) -> set[str]:
    listing = pipeline_ops.git("ls-tree", "-r", "--name-only", "-z", commit)
    return {path for path in listing.split("\0") if path}


def _named(text: str, tracked: set[str]) -> set[str]:
    """Return the tracked files that a command or a script names."""
    directories = [""] + _DIRECTORY.findall(text)
    words = [word.lstrip("@-+") for word in _SEPARATORS.split(text)]
    for module in _MODULE.findall(text):
        path = module.replace(".", "/")
        words += [f"{path}.py", f"{path}/__main__.py", f"{path}/__init__.py"]
    found = {
        posixpath.normpath(posixpath.join(directory, word))
        for directory in directories
        for word in words
        if word
    }
    return found & tracked


def _is_script(path: str) -> bool:
    return posixpath.splitext(path)[1] in _SCRIPT_SUFFIXES


def command_files(commits: list[str], entries: list[dict[str, Any]]) -> set[str]:
    """Return the paths of *commits* that define what the entries run."""
    found: set[str] = set()
    commands = "\n".join(entry["command"] for entry in entries)
    for commit in commits:
        tracked = _tree(commit)
        by_name = {path for path in tracked if _COMMAND_FILE.search(path)}
        named = _named(commands, tracked)
        unread = named | {path for path in by_name if posixpath.basename(path) == "package.json"}
        unread |= {path for path in by_name if path.lower().endswith(("makefile", ".mk"))}
        read: set[str] = set()
        while unread:
            path = unread.pop()
            read.add(path)
            content = pipeline_ops.git_status("show", f"{commit}:{path}").stdout
            further = {name for name in _named(content, tracked) if _is_script(name)}
            named |= further
            unread |= further - read
        found |= by_name | named
    return found
