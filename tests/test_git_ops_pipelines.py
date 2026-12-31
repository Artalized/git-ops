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
"""Startup-validation regression tests for the git-ops git pipelines.

The ``optimize``, ``rebase`` and ``commit`` pipelines ship with the
``git-ops`` pack. Each declares ``agent`` nodes (and ``rebase`` also
declares a ``agent_router`` node; ``optimize`` routes approval through a
deterministic ``script`` node instead), so the engine refuses to start
them unless every contract-bearing node carries a ``contract`` field and a
matching binding profile resolves each contract. These tests deploy the real
pack into a throwaway workspace and run the actual startup validator
end-to-end, guarding against the regressions captured during review:

- A ``agent_router`` node missing its ``contract`` field — produces a FATAL
  ``agent_router node requires contract field`` error and cascades into the downstream
  ``merge`` node's converge list.
- A ``<pipeline>.default.binding.yaml`` that ships but omits a declared
  contract, or resolves it to a workflow the pack does not ship. An absent
  binding file is no longer an error in itself: each contract then resolves to
  ``git-ops:<contract>``, which is what the shipped bindings already declare.

``commit`` is the decomposed, fully-autonomous counterpart: exactly one
``agent`` node, no ``agent_router`` node and no HITL node. It is exercised by the
startup-validation, contract-resolution and binding tests; the router tests
are scoped to the two pipelines that declare agent_router nodes.
"""

from pathlib import Path

import pytest
import yaml

pytest.importorskip("artalized_pipeline")

from artalized_pipeline.binding import pack_manifest_ai_tool
from artalized_pipeline.engine import NodeType, validate_pipeline_startup
from artalized_pipeline.pack_resolution import pack_address, resolve_pack_address

# Root of this pack repository: the pack content sits at its root.
PACK_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

# All git-ops git pipelines that must pass startup validation and resolve
# every contract-bearing node through their default binding.
_PIPELINE_IDS = ("optimize", "rebase", "commit", "land", "update", "integrate", "clean-up")

# The subset that declares ``agent_router`` nodes (the router-contract regression guards
# only apply to these).
_ROUTER_PIPELINE_IDS = ("rebase",)


def _deploy_git_ops(workspace: Path) -> None:
    """git-ops is first-party and resolves from the platform with no pack copy.

    REQ-PLATFORM-031 removed the workspace copy entirely, so the pack itself
    needs nothing done to the workspace to resolve. REQ-PIPELINE-077 changed
    that: every agent node now declares `model` on the pipeline node (the only
    field the engine's `_validate_node_model` honors), so a workspace needs a
    `.artalized/llm_model_mapping.json` mapping every logical name the pack's
    pipelines declare — exactly what a real deployment always carries. This
    writes the same mapping the artalized demo's `llm_model_mapping.json` ships
    (copied to `tests/fixtures/`).
    """
    artalized_dir = workspace / ".artalized"
    artalized_dir.mkdir(parents=True, exist_ok=True)
    (artalized_dir / "llm_model_mapping.json").write_text(
        (FIXTURES_DIR / "llm_model_mapping.json").read_text()
    )


def _deployed_pipeline_path(workspace: Path, pipeline_id: str) -> Path:
    """Return the pack address of a git-ops pipeline, resolved through its layers."""
    address = pack_address("git-ops", "pipelines", f"{pipeline_id}.yaml")
    resolved = resolve_pack_address(workspace, address)
    assert resolved is not None, f"git-ops pipeline did not resolve: {address}"
    return resolved


def _source_pipeline(pipeline_id: str) -> dict:
    path = PACK_ROOT / "pipelines" / f"{pipeline_id}.yaml"
    return yaml.safe_load(path.read_text())["pipeline"]


class TestGitOpsPipelineStartup:
    """Every git pipeline passes the real startup validator with no install."""

    @pytest.mark.parametrize("pipeline_id", _PIPELINE_IDS)
    def test_pipeline_validates_after_deploy(self, pipeline_id, tmp_path):
        """validate_pipeline_startup raises nothing in a bare workspace (bug-004/bug-005)."""
        _deploy_git_ops(tmp_path)
        config = validate_pipeline_startup(tmp_path, _deployed_pipeline_path(tmp_path, pipeline_id))
        assert config.id == pipeline_id

    @pytest.mark.parametrize("pipeline_id", [name for name in _PIPELINE_IDS if name != "clean-up"])
    def test_every_agent_and_router_contract_resolves(self, pipeline_id, tmp_path):
        """The default binding resolves a skill for every agent/agent_router node (bug-005)."""
        _deploy_git_ops(tmp_path)
        config = validate_pipeline_startup(tmp_path, _deployed_pipeline_path(tmp_path, pipeline_id))
        contract_nodes = [
            node for node in config.nodes if node.type in (NodeType.AGENT, NodeType.AGENT_ROUTER)
        ]
        assert contract_nodes, f"{pipeline_id} declares no agent/agent_router nodes"
        unresolved = [node.id for node in contract_nodes if not node.skill]
        assert not unresolved, f"{pipeline_id} nodes with no binding-resolved skill: {unresolved}"

    def test_the_manifest_declares_the_pack_ai_tool(self, tmp_path):
        """The pipelines that ship no binding take their executable from here."""
        _deploy_git_ops(tmp_path)
        assert pack_manifest_ai_tool(tmp_path, "git-ops") == "claude", (
            "git-ops must declare ai_tool 'claude' in manifest.json; its "
            "pipelines that ship no binding file have no other source for it"
        )

    @pytest.mark.parametrize("pipeline_id", _PIPELINE_IDS)
    def test_a_shipped_binding_declares_the_pipeline_it_governs(self, pipeline_id):
        """A binding file is optional, but one that ships must be self-describing.

        Only a pipeline needing a per-pipeline runtime setting the manifest
        cannot carry (`commit`'s `streaming: true`) ships one; the rest
        resolve their contracts implicitly to `git-ops:<contract>`.
        """
        binding = (
            PACK_ROOT / "bindings" / f"{pipeline_id}.default.binding.yaml"
        )
        if not binding.is_file():
            pytest.skip(f"{pipeline_id} resolves its contracts implicitly")
        body = yaml.safe_load(binding.read_text())["binding"]
        assert body["pipeline"] == pipeline_id
        assert body["profile"] == "default"


class TestGitCommitDecomposedTopology:
    """commit is the decomposed, fully-autonomous counterpart to the thin
    REQ-WORKFLOWPACK-013 wrapper: deterministic script nodes plus exactly one
    agent node, and no HITL node."""

    def test_exactly_one_agent_node(self, tmp_path):
        """The decomposed pipeline has exactly one agent node — the semantic
        grouping/message-authorship node — with the rest as script nodes."""
        _deploy_git_ops(tmp_path)
        config = validate_pipeline_startup(
            tmp_path, _deployed_pipeline_path(tmp_path, "commit")
        )
        agent_nodes = [n for n in config.nodes if n.type == NodeType.AGENT]
        assert len(agent_nodes) == 1, (
            f"commit must have exactly one agent node; found {[n.id for n in agent_nodes]}"
        )
        # Every other node is deterministic (script/start); no agent_router node.
        non_agent = [n for n in config.nodes if n.type != NodeType.AGENT]
        assert all(n.type in (NodeType.SCRIPT, NodeType.START) for n in non_agent), (
            "commit's non-agent nodes must all be deterministic "
            f"script/start nodes; found {[(n.id, n.type) for n in non_agent]}"
        )

    def test_no_hitl_node(self):
        """No node is interactive — the pipeline runs fully autonomously, faithful
        to the source workflow's Zero User Interaction principle."""
        nodes = _source_pipeline("commit")["nodes"]
        interactive = [name for name, spec in nodes.items() if spec.get("interactive")]
        assert not interactive, (
            f"commit must have no interactive/HITL node; found {interactive}"
        )

    def test_optional_message_input_is_external(self):
        """The commit-message wording is an optional external (trigger-time)
        input, not a HITL-sourced one."""
        pipeline = _source_pipeline("commit")
        inputs = pipeline.get("inputs", {})
        assert inputs, "commit must declare a trigger-time input"
        # The single input is external-sourced (trigger time), never 'hitl'.
        for spec in inputs.values():
            assert spec.get("source") == "external", (
                "commit inputs must be external (trigger-time), not hitl"
            )

    def test_agent_plan_receives_staged_context(self):
        """The agent node must have the `stage` node's staged-context JSON
        injected as `additional_context`.

        The agent runs with `context: fresh` and its predecessor (`stage`) is a
        script node, so there is no shared session carrying the staged file
        list/diff/wording forward and a real AI tool never sees `upstream_output`.
        The only path that surfaces an upstream node's output to the agent's
        prompt is `additional_context`; without it the agent runs blind and
        cannot produce a grounded commit plan.
        """
        agent_plan = _source_pipeline("commit")["nodes"]["agent_plan"]
        assert agent_plan.get("type") == "agent"
        additional_context = agent_plan.get("additional_context", "")
        assert "${nodes.stage.output}" in additional_context, (
            "agent_plan must inject the stage node's staged-context JSON via "
            "additional_context so the diff reaches the agent; found: "
            f"{additional_context!r}"
        )

    def test_the_plan_comes_from_the_recorded_output(self):
        """The agent records `groups`; its closing message holds no plan."""
        nodes = _source_pipeline("commit")["nodes"]
        assert nodes["execute_plan"]["input"] == {"groups": "${nodes.agent_plan.groups}"}

    def test_runs_isolated_without_ambient_context(self):
        """commit runs isolated and declares nothing back in.

        agent_plan's bundle is self-contained (format rules inline, staged
        context injected, no tool use), so no workspace rule file or MCP
        server is needed; declaring either would only add context to its turn.
        """
        pipeline = _source_pipeline("commit")
        assert pipeline.get("agent_environment") == "isolated"
        assert "instruction_files" not in pipeline
        assert "mcp_servers" not in pipeline
        agent_plan = pipeline["nodes"]["agent_plan"]
        assert "instruction_files" not in agent_plan
        assert "mcp_servers" not in agent_plan

    def test_default_binding_enables_streaming(self):
        """The commit default binding must set `streaming: true` so the
        long-running agent node surfaces incremental output in the run monitor
        instead of buffering silently until completion."""
        binding = PACK_ROOT / "bindings" / "commit.default.binding.yaml"
        body = yaml.safe_load(binding.read_text())["binding"]
        assert body.get("streaming") is True, (
            "commit default binding must enable streaming so agent_plan "
            "output is surfaced live rather than buffered"
        )

    def test_default_binding_declares_only_streaming(self):
        """REQ-PIPELINE-069 AC-005: the binding declares only what it changes --
        `ai_tool` (inheritable from the pack manifest) and `resolve` (the
        pack-of-pipeline identity default) are both now omitted."""
        binding = PACK_ROOT / "bindings" / "commit.default.binding.yaml"
        body = yaml.safe_load(binding.read_text())["binding"]
        assert "ai_tool" not in body
        assert "resolve" not in body

    def test_ai_tool_inherits_from_manifest_and_streaming_still_applies(self, tmp_path):
        """The pipeline still resolves its `commit` contract via the
        implicit pack-of-pipeline fallback, inherits `ai_tool: claude` from
        the pack manifest, and keeps streaming enabled -- all despite the
        binding declaring only `streaming: true`."""
        _deploy_git_ops(tmp_path)
        config = validate_pipeline_startup(
            tmp_path, _deployed_pipeline_path(tmp_path, "commit")
        )
        assert config.ai_tool == "claude"
        assert config.streaming is True
        agent_plan = next(n for n in config.nodes if n.id == "agent_plan")
        assert agent_plan.skill == "git-ops:commit"


class TestGitOpsPipelineRouterContracts:
    """Source pipelines must keep a contract on every agent_router node (bug-004)."""

    @pytest.mark.parametrize("pipeline_id", _ROUTER_PIPELINE_IDS)
    def test_every_router_node_declares_a_contract(self, pipeline_id):
        nodes = _source_pipeline(pipeline_id)["nodes"]
        router_nodes = {name: spec for name, spec in nodes.items() if spec.get("type") == "agent_router"}
        assert router_nodes, f"{pipeline_id} declares no agent_router nodes"
        missing = [name for name, spec in router_nodes.items() if not spec.get("contract")]
        assert not missing, f"{pipeline_id} agent_router nodes missing a contract field: {missing}"

    @pytest.mark.parametrize("pipeline_id", _ROUTER_PIPELINE_IDS)
    def test_every_router_contract_resolves_into_this_pack(self, pipeline_id, tmp_path):
        """Asserted through startup resolution, which is what the runner reads.

        a router contract resolves either through a shipped binding entry or
        implicitly to `git-ops:<contract>`; either way the reference must name
        this pack, or the run dispatches a workflow the pack does not ship.
        """
        _deploy_git_ops(tmp_path)
        config = validate_pipeline_startup(tmp_path, _deployed_pipeline_path(tmp_path, pipeline_id))
        router_nodes = [node for node in config.nodes if node.type == NodeType.AGENT_ROUTER]
        assert router_nodes, f"{pipeline_id} declares no agent_router nodes"
        for node in router_nodes:
            # REQ-PLATFORM-046: startup resolution normalizes `node.contract`
            # itself to its fully pack-qualified `<pack>:<name>` form, the same
            # moment it resolves `node.skill` -- so the implicit-resolution
            # case this test targets has both fields equal, rather than
            # `node.skill` being `node.contract` reprefixed.
            assert node.skill == node.contract, (
                f"{pipeline_id} node '{node.id}' resolves contract "
                f"'{node.contract}' to '{node.skill}' rather than to this pack"
            )
            assert node.contract.startswith("git-ops:"), (
                f"{pipeline_id} node '{node.id}' contract '{node.contract}' "
                f"did not resolve into this pack"
            )
