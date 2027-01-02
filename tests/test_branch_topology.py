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
"""Which type, parent and strategy the topology rules give a branch."""

import json
import sys
from pathlib import Path

import fixture_repository
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import branch_topology


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    return fixture_repository.build(tmp_path / "workspace")


def _override(workspace: Path, configuration: dict) -> None:
    (workspace / ".artalized").mkdir(exist_ok=True)
    (workspace / ".artalized" / "branch-ops.json").write_text(json.dumps(configuration))


def _resolve(workspace: Path, branch: str) -> tuple | None:
    record = branch_topology.resolve_branch_topology(
        branch_topology.GitSource(workspace),
        branch_topology.load_configuration(workspace),
        branch,
    )
    return record and (record["type"], record["parentId"], record["strategy"])


@pytest.mark.parametrize(
    ("branch", "expected"),
    [
        ("master", ("master", None, None)),
        ("develop", ("develop", "master", "merge")),
        ("milestone/v2-auth", ("milestone", "develop", "merge")),
        ("task/login-form", ("task", "milestone/v2-auth", "squash")),
        ("no-such-branch", None),
    ],
)
def test_the_packaged_rules_resolve_a_branch(workspace, branch, expected):
    assert _resolve(workspace, branch) == expected


def test_a_branch_no_rule_matches_gets_the_fallback_type_and_the_trunk(tmp_path):
    repository = tmp_path / "shop"
    repository.mkdir()
    fixture_repository.git(repository, "init", "--quiet", "--initial-branch=main")
    fixture_repository.git(repository, "config", "user.email", "pack@artalized.test")
    fixture_repository.git(repository, "config", "user.name", "Pack Author")
    fixture_repository.commit(repository, "Initial commit")
    fixture_repository.git(repository, "branch", "cart")

    assert _resolve(repository, "cart") == ("task", "main", "squash")


def test_the_workspace_overrides_a_parent(workspace):
    _override(workspace, {"parents": {"task/login-form": "release/1.5"}})

    assert _resolve(workspace, "task/login-form") == ("task", "release/1.5", "squash")


def test_a_fallback_type_that_does_not_exist_is_refused(workspace):
    _override(workspace, {"fallbackType": "nonexistent"})

    with pytest.raises(ValueError, match="fallbackType"):
        branch_topology.load_configuration(workspace)


@pytest.mark.parametrize("tagged", ["task/login-form", "milestone/v2-auth", "develop", "master"])
def test_a_tag_named_like_a_branch_changes_nothing(workspace, tagged):
    fixture_repository.git(workspace, "tag", tagged, "master")

    assert _resolve(workspace, "task/login-form") == ("task", "milestone/v2-auth", "squash")
    assert _resolve(workspace, "develop") == ("develop", "master", "merge")
