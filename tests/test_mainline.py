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

"""Which branch a repository treats as its main one, when nothing is configured."""

import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).parent.parent / "scripts" / "mainline.py"


def _mainline(repository: Path) -> str:
    return subprocess.run(
        [sys.executable, str(_SCRIPT)], cwd=repository, capture_output=True, text=True, check=True
    ).stdout.strip()


def _git(repository: Path, *arguments: str) -> None:
    identity = ["-c", "user.name=Pack", "-c", "user.email=pack@artalized.test"]
    subprocess.run(["git", *identity, *arguments], cwd=repository, check=True, capture_output=True)


def _repository(path: Path, first: str, *others: str) -> Path:
    path.mkdir()
    _git(path, "init", f"--initial-branch={first}")
    _git(path, "commit", "--allow-empty", "-m", "chore: start")
    for branch in others:
        _git(path, "branch", branch)
    return path


@pytest.mark.parametrize(
    ("branches", "expected"),
    [
        (["main"], "main"),
        (["master", "feature"], "master"),
        (["develop", "main"], "main"),
        (["feature"], "main"),
    ],
)
def test_the_branch_names_decide_without_a_remote(tmp_path, branches, expected):
    assert _mainline(_repository(tmp_path / "shop", *branches)) == expected


@pytest.mark.parametrize(
    ("branches", "expected"),
    [
        (["master", "main"], "master"),
        (["main", "master"], "main"),
        (["develop", "main"], "main"),
        (["production", "feature"], "production"),
    ],
)
def test_the_default_branch_of_the_remote_decides_otherwise(tmp_path, branches, expected):
    origin = _repository(tmp_path / "origin", *branches)
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", str(origin), str(clone))
    _git(clone, "checkout", "-b", "work")

    assert _mainline(clone) == expected


def test_the_configured_name_comes_first(tmp_path):
    repository = _repository(tmp_path / "shop", "main")
    (repository / ".artalized").mkdir()
    (repository / ".artalized" / "config.json").write_text('{"mainline_branch": "release"}')

    assert _mainline(repository) == "release"


@pytest.mark.parametrize("content", ["not json", "[]", '{"mainline_branch": 3}'])
def test_an_unusable_configuration_is_ignored(tmp_path, content):
    repository = _repository(tmp_path / "shop", "main")
    (repository / ".artalized").mkdir()
    (repository / ".artalized" / "config.json").write_text(content)

    assert _mainline(repository) == "main"
