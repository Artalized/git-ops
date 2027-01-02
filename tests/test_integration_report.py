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

"""The integration report, rendered from a state written by hand over a real repository."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import integration
import integration_report

_SENTENCE = (
    "only recognized test names were checked, "
    "and their assertions are not compared: read this diff."
)
_UNRECOGNIZED_SENTENCE = (
    "no test names were recognized, "
    "so neither the tests nor their assertions were compared: read this diff."
)
_BASE_FILES = {
    "app.txt": "one\n",
    "tests/test_app.py": "def test_app():\n    assert value() == 1\n",
    "tests/test_more.py": "def test_more():\n    assert value() == 2\n",
}


def _git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments], check=True, capture_output=True, text=True
    )
    return completed.stdout


def _commit(repository: Path, message: str, files: dict[str, str]) -> str:
    for name, content in files.items():
        target = repository / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(repository, "add", "--all")
    _git(repository, "commit", "--quiet", "--message", message)
    return _git(repository, "rev-parse", "HEAD").strip()


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository with one commit; the report's git calls run in the working directory."""
    path = tmp_path / "repository"
    path.mkdir()
    _git(path, "init", "--quiet", "--initial-branch=main")
    _git(path, "config", "user.email", "fixture@artalized.test")
    _git(path, "config", "user.name", "Fixture Author")
    _commit(path, "chore: base", _BASE_FILES)
    monkeypatch.chdir(path)
    return path


def _report(
    repository: Path,
    repaired: dict[str, str],
    outcome: str = integration.ASSISTED,
    **test_files: list[str],
) -> str:
    """Render the report of one branch whose merge an agent changed by *repaired*.

    *test_files* are the record's lists of repaired test files.
    """
    target_sha = _git(repository, "rev-parse", "HEAD").strip()
    branch_sha = _commit(repository, "fix: repair", repaired)
    state: dict[str, Any] = {
        "target": "main",
        "target_sha": target_sha,
        "integration_branch": "artalized-integrate/example",
        "integration_head": branch_sha,
        "tests": [],
        "order": ["beta"],
        "branches": {"beta": {"sha": branch_sha, "files": sorted(repaired)}},
        "records": {
            "beta": {
                "outcome": outcome,
                "reason": "it conflicts in " + ", ".join(sorted(repaired)),
                "tests": [],
                "diff": _git(repository, "diff", target_sha, branch_sha),
                "output": "",
                **test_files,
            }
        },
        "baseline": [],
        "final": [],
    }
    return integration_report.render(state)


def test_a_repaired_test_file_carries_the_sentence_about_assertions(repository: Path) -> None:
    repaired = {"app.txt": "two\n", "tests/test_app.py": "def test_app():\n    assert value()\n"}

    report = _report(repository, repaired, names_checked=["tests/test_app.py"])

    lines = report.splitlines()
    heading = lines.index("Changes made by the agent (included in the result):")
    assert lines[heading + 1] == f"In tests/test_app.py {_SENTENCE}"
    assert lines[heading + 2] == "```diff"


def test_every_repaired_test_file_is_named_once(repository: Path) -> None:
    repaired = {
        "tests/test_app.py": "def test_app():\n    assert value()\n",
        "tests/test_more.py": "def test_more():\n    assert value()\n",
    }

    report = _report(repository, repaired, names_checked=sorted(repaired))

    assert f"In tests/test_app.py, tests/test_more.py {_SENTENCE}" in report
    assert report.count("assertions are not compared") == 1


def test_a_file_without_recognized_names_is_not_called_kept(repository: Path) -> None:
    repaired = {"src/AppTest.java": "class AppTest {}\n"}

    report = _report(
        repository, repaired, names_checked=[], names_unrecognized=["src/AppTest.java"]
    )

    assert f"In src/AppTest.java {_UNRECOGNIZED_SENTENCE}\n```diff" in report
    assert "recognized test names were checked" not in report


def test_a_repair_without_a_test_file_carries_no_sentence(repository: Path) -> None:
    report = _report(repository, {"app.txt": "two\n"}, names_checked=[], names_unrecognized=[])

    assert "Changes made by the agent (included in the result):" in report
    assert "compared" not in report


def test_a_record_of_an_older_run_renders_without_a_sentence(repository: Path) -> None:
    report = _report(repository, {"tests/test_app.py": "def test_app():\n    pass\n"})

    assert "Changes made by the agent (included in the result):" in report
    assert "compared" not in report


def test_a_discarded_repair_carries_no_sentence(repository: Path) -> None:
    repaired = {"tests/test_app.py": "def test_app():\n    assert value()\n"}

    report = _report(
        repository, repaired, outcome=integration.SET_ASIDE, names_checked=sorted(repaired)
    )

    assert "Changes made by the agent (discarded):" in report
    assert "compared" not in report


def test_the_readme_names_the_sentences_of_the_report() -> None:
    readme = Path(__file__).resolve().parents[1] / "README.md"
    text = " ".join(readme.read_text(encoding="utf-8").split())

    assert "Weakened assertions are not detected" in text
    assert f'"{integration_report.ASSERTIONS_NOT_COMPARED}"' in text
    assert f'"{integration_report.NOTHING_COMPARED}"' in text
