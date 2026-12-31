#!/usr/bin/env bash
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
#
# Pipeline node: route-approval.
#
# Deterministically routes the optimize approval gate. Reads
# `.artalized/config.json`; when the key `optimize_approval_required` is present
# AND truthy it selects the `approval-needed` branch (the human approval gate),
# otherwise the `auto` branch (apply without a gate).
#
# This replaces an earlier `logic` node that delegated the same check to the
# LLM: a boolean config lookup is deterministic and belongs in code, not in a
# non-deterministic model call.
#
# Stdin: the upstream node output (ignored — routing depends only on config).
# Stdout: exactly one branch key on the last line — `approval-needed` or `auto`
#         — matched by the node's `outputs.map` to the same-named channel.
# Side effects: none (read-only).

set -euo pipefail

# Drain stdin so the upstream producer never blocks on a full pipe, then ignore
# it: the routing decision depends solely on the config file.
cat >/dev/null || true

DECISION=$(python3 -c "
import json

required = False
try:
    with open('.artalized/config.json') as handle:
        config = json.load(handle)
    if isinstance(config, dict):
        required = bool(config.get('optimize_approval_required', False))
except (OSError, ValueError):
    # No config file, or unreadable/malformed: default to the safe non-gated
    # 'auto' route (matches the historical 'Otherwise -> auto' contract).
    required = False

print('approval-needed' if required else 'auto')
")

echo "route-approval: optimize_approval_required -> ${DECISION}" >&2
echo "${DECISION}"
