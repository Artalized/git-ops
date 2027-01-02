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

"""The first report of `integrate` names what it found with one word: text conflicts."""

import importlib.util
from pathlib import Path
from types import ModuleType

PACK_ROOT = Path(__file__).resolve().parents[1]


def _survey() -> ModuleType:
    path = PACK_ROOT / "nodes" / "integrate" / "scripts" / "survey.py"
    spec = importlib.util.spec_from_file_location("integrate_survey", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _branch(collisions: dict[str, list[str]]) -> dict:
    return {"unrelated": False, "collisions": collisions, "files": ["app.txt"], "contains": []}


def test_the_report_counts_and_lists_text_conflicts():
    branches = {
        "alpha": _branch({"beta": ["app.txt"], "main": ["app.txt"]}),
        "beta": _branch({"alpha": ["app.txt"]}),
        "gamma": _branch({}),
    }

    report = _survey()._report("main", branches, ["gamma", "beta", "alpha"])

    assert "- alpha: text conflict with beta in app.txt" in report
    assert "- gamma: no text conflicts" in report
    assert "1. gamma (no text conflicts, 1 changed files)" in report
    assert "2. beta (1 text conflict, 1 changed files)" in report
    assert "3. alpha (2 text conflicts, 1 changed files)" in report
    assert "colli" not in report
