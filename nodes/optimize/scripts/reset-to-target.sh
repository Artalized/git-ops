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
# Pipeline node: reset-to-target (arch-002 worktree-isolated redesign;
# REQ-PACK-015 lightweight strategy).
#
# worktree-isolated: rewinds the branch and unstages its changes INSIDE the
# scratch worktree: `git reset --soft <base-commit>` followed by
# `git reset HEAD`. The first call rewinds the temp branch pointer while
# preserving every change in the index; the second unstages those changes so
# execute-plan can re-stage them in logical groups.
#
# lightweight: there is no index and no working tree to reset, so instead of
# resetting anything this seeds the rewrite base — REBUILT_HEAD, the commit
# execute-plan's plumbing rewrite will build on top of — to the base
# commit.
#
# The base commit is where the source branch left the target
# (check-preconditions.sh), on both paths.
#
# Stdin: the groups agent-analyze-plan recorded, as JSON. Passed
#        through verbatim so the downstream execute-plan node sees it — this
#        pass-through is load-bearing on both paths.
# Stdout: stdin re-emitted unchanged.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_optimize-common.sh
source "${SCRIPT_DIR}/_optimize-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: reset-to-target.sh

Soft-resets the temp branch to the commit where it left the target and unstages all changes,
inside the scratch worktree. Reads context from the shared optimize.state file.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

PASS_THROUGH=$(cat || true)

STATE_FILE=$(optimize_state_file)
if [[ ! -f "${STATE_FILE}" ]]; then
    echo "ERROR: state file not found at '${STATE_FILE}'. check-preconditions.sh must run first." >&2
    exit 1
fi

# shellcheck disable=SC1090
source "${STATE_FILE}"

if [[ -z "${BASE_COMMIT:-}" ]]; then
    echo "ERROR: BASE_COMMIT not set in '${STATE_FILE}'." >&2
    exit 1
fi

if [[ "${STRATEGY:-worktree-isolated}" == "lightweight" ]]; then
    REBUILT_HEAD=$(git rev-parse "${BASE_COMMIT}^{commit}")
    printf 'REBUILT_HEAD=%s\n' "${REBUILT_HEAD}" >>"${STATE_FILE}"

    echo "Lightweight strategy: seeded rewrite base to '${BASE_COMMIT}' (${REBUILT_HEAD})." >&2
else
    if [[ -z "${WORKTREE_DIR:-}" ]]; then
        echo "ERROR: WORKTREE_DIR not set in '${STATE_FILE}'. create-side-branch.sh must run first." >&2
        exit 1
    fi

    cd "${WORKTREE_DIR}"

    git reset --soft "${BASE_COMMIT}" >&2
    git reset HEAD >&2

    echo "Soft-reset to '${BASE_COMMIT}' and unstaged all changes in '${WORKTREE_DIR}'." >&2
fi

if [[ -n "${PASS_THROUGH}" ]]; then
    printf '%s' "${PASS_THROUGH}"
fi
