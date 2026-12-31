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
# Pipeline node: capture-pre-tree (arch-002 worktree-isolated redesign;
# REQ-PACK-015 lightweight strategy).
#
# worktree-isolated: captures the pre-optimization tree hash of the source
# branch tip from inside the scratch worktree (HEAD there is
# "<source>-optimize", which still points at the source tip until
# reset-to-target runs).
#
# lightweight: has no scratch worktree and no HEAD of its own — reading the
# caller's HEAD would be wrong (the caller may be standing on an unrelated
# branch) — so the tree is read directly from the pinned SOURCE_TIP commit.
#
# Both paths emit the agent's input to stdout. MUST run before any rewrite so
# the downstream verify-tree-integrity node can confirm the optimized
# content matches exactly.
#
# Stdin: ignored.
# Stdout: a single JSON line with source_branch, target_branch, mode, source_ref,
#         base_commit and pre_tree.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_optimize-common.sh
source "${SCRIPT_DIR}/_optimize-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: capture-pre-tree.sh

Captures the pre-optimization tree hash and emits it to stdout as JSON, together
with the branches, their resolved refs and the mode. Also writes PRE_TREE to the shared optimize.state for later verification.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

cat >/dev/null || true

STATE_FILE=$(optimize_state_file)
if [[ ! -f "${STATE_FILE}" ]]; then
    echo "ERROR: state file not found at '${STATE_FILE}'. check-preconditions.sh must run first." >&2
    exit 1
fi

# shellcheck disable=SC1090
source "${STATE_FILE}"

if [[ "${STRATEGY:-worktree-isolated}" == "lightweight" ]]; then
    if [[ -z "${SOURCE_TIP:-}" ]]; then
        echo "ERROR: SOURCE_TIP not set in '${STATE_FILE}'. check-preconditions.sh must run first." >&2
        exit 1
    fi

    PRE_TREE=$(git rev-parse "${SOURCE_TIP}^{tree}")
    if [[ -z "${PRE_TREE}" ]]; then
        echo "ERROR: failed to resolve '${SOURCE_TIP}^{tree}'." >&2
        exit 1
    fi
else
    if [[ -z "${WORKTREE_DIR:-}" ]]; then
        echo "ERROR: WORKTREE_DIR not set in '${STATE_FILE}'. create-side-branch.sh must run first." >&2
        exit 1
    fi

    cd "${WORKTREE_DIR}"

    PRE_TREE=$(git rev-parse HEAD^{tree})
    if [[ -z "${PRE_TREE}" ]]; then
        echo "ERROR: failed to resolve HEAD^{tree} in '${WORKTREE_DIR}'." >&2
        exit 1
    fi
fi

{
    printf 'PRE_TREE=%s\n' "${PRE_TREE}"
} >>"${STATE_FILE}"

python3 -c '
import json, sys
keys = ("source_branch", "target_branch", "mode", "source_ref", "base_commit", "pre_tree")
print(json.dumps(dict(zip(keys, sys.argv[1:], strict=True))))
' "${SOURCE_BRANCH}" "${TARGET_BRANCH}" "${MODE}" "${SOURCE_REF}" "${BASE_COMMIT}" "${PRE_TREE}"
