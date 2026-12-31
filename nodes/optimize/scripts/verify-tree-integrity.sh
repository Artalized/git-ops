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
# Pipeline node: verify-tree-integrity (arch-002 worktree-isolated redesign;
# REQ-PACK-015 lightweight strategy). This is the non-bypassable safety gate —
# reused unmodified on both paths, only the source of CURRENT_TREE changes.
#
# worktree-isolated: compares HEAD^{tree} INSIDE the scratch worktree to the
# PRE_TREE captured by capture-pre-tree.sh. On abort BOTH the scratch worktree
# and the "<source>-optimize" branch are preserved (cleanup runs only after
# apply).
#
# lightweight: compares REBUILT_HEAD^{tree} (the finished rewrite tip built by
# execute-plan.sh) to PRE_TREE. On abort the rebuilt commit is preserved as an
# unreferenced object (inspectable via `git show`/`git log`) and the source
# branch is not moved — there is no worktree or branch to preserve instead.
#
# A mismatch indicates the optimization lost or corrupted file content and is
# unrecoverable: the script exits non-zero with both hashes reported. This is
# the non-bypassable safety gate from the source workflow's TWO-PHASE
# VERIFICATION guarantee.
#
# Stdin: passed through verbatim so downstream consumers still see what
#        validate-commits emitted.
# Stdout: stdin re-emitted on success.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_optimize-common.sh
source "${SCRIPT_DIR}/_optimize-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: verify-tree-integrity.sh

Compares the scratch worktree HEAD^{tree} to the captured PRE_TREE. Exits
non-zero on mismatch with both hashes reported; the scratch worktree and branch
are preserved.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

PASS_THROUGH=$(cat || true)

STATE_FILE=$(optimize_state_file)
if [[ ! -f "${STATE_FILE}" ]]; then
    echo "ERROR: state file not found at '${STATE_FILE}'. capture-pre-tree.sh must run first." >&2
    exit 1
fi

# shellcheck disable=SC1090
source "${STATE_FILE}"

if [[ -z "${PRE_TREE:-}" ]]; then
    echo "ERROR: PRE_TREE not set in '${STATE_FILE}'. capture-pre-tree.sh must run first." >&2
    exit 1
fi

if [[ "${STRATEGY:-worktree-isolated}" == "lightweight" ]]; then
    if [[ -z "${REBUILT_HEAD:-}" ]]; then
        echo "ERROR: REBUILT_HEAD not set in '${STATE_FILE}'. execute-plan.sh must run first." >&2
        exit 1
    fi

    CURRENT_TREE=$(git rev-parse "${REBUILT_HEAD}^{tree}")
else
    if [[ -z "${WORKTREE_DIR:-}" ]]; then
        echo "ERROR: WORKTREE_DIR not set in '${STATE_FILE}'. create-side-branch.sh must run first." >&2
        exit 1
    fi

    cd "${WORKTREE_DIR}"

    CURRENT_TREE=$(git rev-parse HEAD^{tree})
fi

if [[ "${CURRENT_TREE}" != "${PRE_TREE}" ]]; then
    if [[ "${STRATEGY:-worktree-isolated}" == "lightweight" ]]; then
        cat >&2 <<EOF
TREE INTEGRITY MISMATCH:
  pre_tree    = ${PRE_TREE}
  current_tree = ${CURRENT_TREE}

The optimized history does not match the original content. Aborting the
pipeline. The rebuilt commit '${REBUILT_HEAD}' is preserved as an
unreferenced object and can be inspected with 'git show'/'git log' —
the source branch was not moved.
EOF
    else
        cat >&2 <<EOF
TREE INTEGRITY MISMATCH:
  pre_tree    = ${PRE_TREE}
  current_tree = ${CURRENT_TREE}

The optimized history does not match the original content. Aborting the
pipeline. The scratch worktree '${WORKTREE_DIR}' and branch
'${TEMP_BRANCH:-${SOURCE_BRANCH:-<unknown>}-optimize}' are preserved for
investigation — inspect them manually before retrying.
EOF
    fi
    exit 1
fi

echo "Tree integrity verified: ${CURRENT_TREE} matches captured pre-optimization tree." >&2

if [[ -n "${PASS_THROUGH}" ]]; then
    printf '%s' "${PASS_THROUGH}"
fi
