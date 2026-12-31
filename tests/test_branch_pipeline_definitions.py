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

"""The shipped pipeline definitions, their prefab wiring and their bindings.

What is asserted here is the shape the engine reads on pack install: both
pipelines exist under `pipelines/`, every git node they run is a pack-owned
prefab defined exactly once and referenced by both, the AI node names a contract
that every shipped binding profile resolves, and each node script the prefabs
point at is deployed with the pack.
"""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

PACK_ROOT = Path(__file__).resolve().parents[1]
PACK_NAME = "git-ops"
PACK_ADDRESS_PREFIX = f"{PACK_NAME}:"

PIPELINE_FILES = {"integrate": "land.yaml", "update": "update.yaml"}
PIPELINE_IDS = {"integrate": "land", "update": "update"}
BINDING_PROFILES = ("default", "mock", "escalate")
MOCK_WORKFLOWS = ("branch-review", "branch-review-low-confidence")


def load_pipeline(name: str) -> dict[str, Any]:
    """Return the `pipeline:` mapping of one shipped pipeline."""
    document = yaml.safe_load((PACK_ROOT / "pipelines" / PIPELINE_FILES[name]).read_text())
    return document["pipeline"]


def prefab_references(pipeline: dict[str, Any]) -> set[str]:
    """Return the prefab node names *pipeline* references."""
    return {
        node["prefab"].split(":", 1)[1]
        for node in pipeline["nodes"].values()
        if "prefab" in node
    }


@pytest.fixture(params=sorted(PIPELINE_FILES))
def pipeline_name(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture(params=MOCK_WORKFLOWS)
def profile_workflow(request: pytest.FixtureRequest) -> str:
    return request.param


def test_both_pipelines_are_shipped_under_pipelines(pipeline_name: str) -> None:
    assert (PACK_ROOT / "pipelines" / PIPELINE_FILES[pipeline_name]).is_file()


def test_each_pipeline_declares_its_identity_and_provenance(pipeline_name: str) -> None:
    pipeline = load_pipeline(pipeline_name)
    assert pipeline["id"] == PIPELINE_IDS[pipeline_name]
    assert pipeline["pack"] == "artalized/git-ops"
    assert pipeline["user_invocable"] is True


def test_each_pipeline_declares_its_launch_metadata(pipeline_name: str) -> None:
    """The platform refuses to register a launchable pack pipeline without it."""
    pipeline = load_pipeline(pipeline_name)
    description = pipeline["description"]
    assert description and "\n" not in description and len(description) <= 160
    assert 1 <= len(pipeline["keywords"]) <= 8
    assert all(keyword and len(keyword) <= 40 for keyword in pipeline["keywords"])


def test_each_pipeline_declares_its_trigger_input(pipeline_name: str) -> None:
    declared = load_pipeline(pipeline_name)["inputs"]
    assert set(declared) == {"branch_id", "approval"}
    assert declared["branch_id"]["source"] == "external"
    assert declared["branch_id"]["label"]
    # No default, so the platform refuses a trigger that omits it.
    assert "default" not in declared["branch_id"]
    # An older app sends no approval mode and keeps the behaviour it knows.
    assert declared["approval"]["default"] == "when_unsure"
    assert declared["approval"]["type"] == "choice"
    assert declared["approval"]["choices"] == ["when_unsure", "always", "never"]


def test_the_nodes_that_route_and_ask_know_the_approval_mode(pipeline_name: str) -> None:
    nodes = load_pipeline(pipeline_name)["nodes"]
    for name in ("gate", "escalate"):
        assert nodes[name]["input"]["approval"] == "${pipeline.approval}"


def test_each_pipeline_carries_its_direction_as_a_variable(pipeline_name: str) -> None:
    assert load_pipeline(pipeline_name)["variables"]["direction"] == pipeline_name


def test_each_pipeline_runs_tests_review_and_the_integration_in_order(pipeline_name: str) -> None:
    nodes = load_pipeline(pipeline_name)["nodes"]
    assert nodes["tests"]["input"]["plan"] == "${nodes.precheck.plan}"
    assert nodes["changes"]["input"]["upstream_output"] == "${nodes.tests.passed}"
    assert nodes["review"]["input"] == {"changes": "${nodes.changes.changes}"}
    assert nodes["review"]["tools"] == []
    assert nodes["gate"]["input"]["review"] == "${nodes.review.output}"
    assert nodes["integrate_autonomous"]["input"]["gate"] == "${nodes.gate.autonomous}"
    assert nodes["escalate"]["input"]["gate"] == "${nodes.gate.escalate}"
    assert nodes["integrate_supervised"]["input"]["gate"] == "${nodes.escalate.proceed}"
    assert nodes["aborted"]["input"]["reason"] == "${nodes.escalate.abort}"


def test_no_node_references_more_than_one_upstream(pipeline_name: str) -> None:
    """Every node is activated by exactly one producer.

    A `${nodes.<id>.<key>}` reference is an activation edge: the engine enqueues
    a consumer as soon as the producer it references completes, with no join. A
    node referencing two producers therefore runs at the earlier one's
    completion, ahead of its place in the graph -- so the graph carries at most
    one node reference per node, and what a later node needs from an earlier one
    it re-derives from the pipeline-scoped trigger inputs instead.
    """
    for name, node in load_pipeline(pipeline_name)["nodes"].items():
        referenced = {
            value.split(".")[1]
            for value in node.get("input", {}).values()
            if isinstance(value, str) and value.startswith("${nodes.")
        }
        assert len(referenced) <= 1, f"node '{name}' references {sorted(referenced)}"


def test_every_derived_node_carries_the_trigger_inputs(pipeline_name: str) -> None:
    nodes = load_pipeline(pipeline_name)["nodes"]
    for name in (
        "changes",
        "gate",
        "integrate_autonomous",
        "escalate",
        "integrate_supervised",
        "push",
    ):
        assert nodes[name]["input"]["branch_id"] == "${pipeline.branch_id}"
        assert nodes[name]["input"]["direction"] == "${pipeline.direction}"


def test_the_push_node_sits_only_behind_the_human_turn(pipeline_name: str) -> None:
    nodes = load_pipeline(pipeline_name)["nodes"]
    assert nodes["push"]["input"]["upstream_output"] == "${nodes.integrate_supervised.output}"


def test_no_pipeline_defines_a_git_node_inline(pipeline_name: str) -> None:
    for name, node in load_pipeline(pipeline_name)["nodes"].items():
        assert "script" not in node, f"node '{name}' restates a script instead of referencing a prefab"


def test_both_pipelines_reference_the_same_prefab_set() -> None:
    references = {name: prefab_references(load_pipeline(name)) for name in PIPELINE_FILES}
    assert references["integrate"] == references["update"]
    assert references["integrate"] == {
        "precheck",
        "run-tests",
        "describe-change",
        "confidence-gate",
        "apply-integration",
        "escalate",
        "push",
        "abort",
    }


def test_every_prefab_reference_resolves_to_one_definition(pipeline_name: str) -> None:
    for reference in prefab_references(load_pipeline(pipeline_name)):
        assert (PACK_ROOT / "nodes" / reference / "node.yaml").is_file()


def test_every_prefab_script_is_shipped_at_its_pack_address() -> None:
    for definition in sorted((PACK_ROOT / "nodes").glob("*/node.yaml")):
        declared = yaml.safe_load(definition.read_text())
        if declared["type"] != "script":
            continue
        script = declared["script"]
        assert script.startswith(PACK_ADDRESS_PREFIX), script
        shipped = PACK_ROOT / script[len(PACK_ADDRESS_PREFIX):]
        assert shipped.is_file(), shipped
        # The engine spawns the file directly, so it must carry its own shebang
        # and its executable bit.
        assert shipped.read_text().startswith("#!"), shipped
        assert shipped.stat().st_mode & 0o111, shipped


def test_every_output_channel_read_from_a_script_node_is_declared(pipeline_name: str) -> None:
    """A script node has no implicit `output` channel, so the engine refuses the run."""
    nodes = load_pipeline(pipeline_name)["nodes"]
    for name, node in nodes.items():
        for value in node.get("input", {}).values():
            if not value.startswith("${nodes."):
                continue
            producer, channel = value.removeprefix("${nodes.").removesuffix("}").split(".")
            if "prefab" not in nodes[producer]:
                continue
            definition = nodes[producer]["prefab"].split(":", 1)[1]
            declared = yaml.safe_load(
                (PACK_ROOT / "nodes" / definition / "node.yaml").read_text()
            ).get("outputs", {})
            channels = declared["map"].values() if "map" in declared else declared
            assert channel in channels, f"'{name}' reads undeclared '{producer}.{channel}'"


def test_the_escalation_node_is_the_only_interactive_one() -> None:
    interactive = {
        definition.parent.name
        for definition in (PACK_ROOT / "nodes").glob("*/node.yaml")
        if yaml.safe_load(definition.read_text()).get("interactive")
    }
    assert interactive == {"escalate"}


def test_the_escalation_node_routes_both_decisions() -> None:
    declared = yaml.safe_load((PACK_ROOT / "nodes" / "escalate" / "node.yaml").read_text())
    assert declared["outputs"]["map"] == {"proceed": "proceed", "abort": "abort"}


def test_the_ai_node_declares_a_contract_and_no_implementation(pipeline_name: str) -> None:
    review = load_pipeline(pipeline_name)["nodes"]["review"]
    assert review["type"] == "agent"
    assert review["contract"] == "branch-review"
    assert "prompt" not in review and "script" not in review


def test_the_ai_node_restates_no_outputs(pipeline_name: str) -> None:
    """A contract-based agent node may not carry its own `outputs:` block."""
    assert "outputs" not in load_pipeline(pipeline_name)["nodes"]["review"]


def test_the_scripted_reviews_close_with_the_contracts_json(profile_workflow: str) -> None:
    """The gate reads the review off the agent's output channel, so it is there."""
    workflow = yaml.safe_load(
        (PACK_ROOT / "mock-workflows" / f"{profile_workflow}.yaml").read_text()
    )
    reported = json.loads(workflow["stdout"][-1])
    assert set(reported) == {"confidence", "summary"}


def test_the_declared_contract_is_shipped() -> None:
    contract = json.loads((PACK_ROOT / "contracts" / "branch-review.json").read_text())
    assert contract["name"] == "branch-review"
    assert set(contract["output"]) == {"confidence", "summary"}
    assert (PACK_ROOT / "nodes" / "branch-review" / "context.md").is_file()


@pytest.mark.parametrize("profile", BINDING_PROFILES)
def test_every_profile_binds_the_contract_for_every_pipeline(pipeline_name: str, profile: str) -> None:
    pipeline_id = PIPELINE_IDS[pipeline_name]
    path = PACK_ROOT / "bindings" / f"{pipeline_id}.{profile}.binding.yaml"
    assert path.is_file()
    binding = yaml.safe_load(path.read_text())["binding"]
    assert binding["pipeline"] == pipeline_id
    assert binding["profile"] == profile
    assert binding["ai_tool"]
    assert binding["resolve"]["branch-review"]


@pytest.mark.parametrize("profile", ("mock", "escalate"))
def test_the_scripted_profiles_resolve_to_a_shipped_mock_workflow(profile: str) -> None:
    binding = yaml.safe_load(
        (PACK_ROOT / "bindings" / f"land.{profile}.binding.yaml").read_text()
    )["binding"]
    reference = binding["resolve"]["branch-review"]
    assert reference.startswith("mock:")
    assert (PACK_ROOT / "mock-workflows" / f"{reference.split(':', 1)[1]}.yaml").is_file()


def test_the_confidence_threshold_lives_in_the_pack_configuration() -> None:
    settings = json.loads((PACK_ROOT / "scripts" / "topology.json").read_text())
    assert 0 < settings["confidenceThreshold"] <= 1
    assert settings["publishEnabled"] is False
