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
"""The git-ops nodes that reach origin declare the access they need (REQ-SECURITY-012).

Once a run captures the workspace origin, a sandboxed script node reaches origin only through the
git publish broker, and a node that declares ``capabilities.publish_branch`` (one named branch,
optionally ``force: true``) is the only kind allowed to push, and one that declares
``capabilities.fetch_origin`` is the only kind allowed to read origin (``git fetch``,
``git remote update``, ``git ls-remote``). The two pipelines that push declare exactly the branch
they publish, the two precondition checks that run ``git remote update`` declare the read-only
fetch, and no other node declares either grant.
"""

from pathlib import Path

import pytest
import yaml

PACK_ROOT = Path(__file__).resolve().parents[1]
PIPELINES_DIR = PACK_ROOT / "pipelines"

# The only nodes that push to origin, with the publish request each must declare.
_PUSH_NODES = {
    ("integrate", "push"): {"branch": "${nodes.apply.target}", "force": False},
    ("commit", "push"): {"branch": "${nodes.validate_commits.branch}"},
    ("rebase", "push_to_remote"): {"branch": "${pipeline.source_branch}", "force": True},
}

# The only nodes that read origin (`git remote update`), which declare `fetch_origin` and nothing
# that publishes.
_FETCH_NODES = {("rebase", "check_preconditions"), ("optimize", "check_preconditions")}


def _pipeline(pipeline_id: str) -> dict:
    path = PIPELINES_DIR / f"{pipeline_id}.yaml"
    return yaml.safe_load(path.read_text())["pipeline"]


def _publish_declarations() -> dict[tuple[str, str], dict]:
    """Every (pipeline id, node id) that declares ``publish_branch``, with its request."""
    declarations = {}
    for path in sorted(PIPELINES_DIR.glob("*.yaml")):
        pipeline = yaml.safe_load(path.read_text())["pipeline"]
        for node_id, node in pipeline["nodes"].items():
            capabilities = node.get("capabilities") or {}
            if "publish_branch" in capabilities:
                declarations[(pipeline["id"], node_id)] = capabilities["publish_branch"]
    return declarations


def _fetch_declarations() -> set[tuple[str, str]]:
    """Every (pipeline id, node id) that declares ``fetch_origin: true``."""
    declared = set()
    for path in sorted(PIPELINES_DIR.glob("*.yaml")):
        pipeline = yaml.safe_load(path.read_text())["pipeline"]
        for node_id, node in pipeline["nodes"].items():
            if (node.get("capabilities") or {}).get("fetch_origin") is True:
                declared.add((pipeline["id"], node_id))
    return declared


class TestPushNodesDeclareThePublishedBranch:
    def test_commit_push_publishes_the_branch_the_run_committed_on(self):
        capabilities = _pipeline("commit")["nodes"]["push"]["capabilities"]

        assert capabilities["publish_branch"] == {"branch": "${nodes.validate_commits.branch}"}

    def test_rebase_push_force_publishes_the_source_branch(self):
        capabilities = _pipeline("rebase")["nodes"]["push_to_remote"]["capabilities"]

        assert capabilities["publish_branch"] == {
            "branch": "${pipeline.source_branch}",
            "force": True,
        }

    def test_rebase_branch_reference_is_a_declared_required_input(self):
        source_branch = _pipeline("rebase")["inputs"]["source_branch"]

        assert source_branch["source"] == "external"
        assert "default" not in source_branch


class TestNoOtherNodeDeclaresPublishBranch:
    def test_only_the_push_nodes_declare_publish_branch(self):
        assert _publish_declarations() == _PUSH_NODES


class TestPreconditionChecksDeclareTheOriginRead:
    @pytest.mark.parametrize("pipeline_id", ["rebase", "optimize"])
    def test_the_precondition_check_declares_read_only_origin_access(self, pipeline_id):
        capabilities = _pipeline(pipeline_id)["nodes"]["check_preconditions"]["capabilities"]

        assert capabilities == {"fetch_origin": True}

    @pytest.mark.parametrize("pipeline_id", ["rebase", "optimize"])
    def test_the_declared_node_still_runs_the_remote_update(self, pipeline_id):
        script = PACK_ROOT / "nodes" / pipeline_id / "scripts" / "check-preconditions.sh"

        assert "git remote update" in script.read_text()

    def test_only_the_two_precondition_checks_declare_fetch_origin(self):
        assert _fetch_declarations() == _FETCH_NODES
