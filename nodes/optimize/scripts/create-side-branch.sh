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
# Pipeline node: create-side-branch (both strategies: worktree-isolated and
# lightweight).
#
# worktree-isolated: creates the temporary "<source>-optimize" branch inside a
# DEDICATED throwaway scratch worktree (git worktree add), leaving the caller's
# working tree and current HEAD completely untouched. Every downstream rewrite
# step runs inside that scratch worktree. The branch name is deliberately
# distinct from rebase's "<source>-rebase". A leftover of an earlier run is
# reclaimed first. A branch with that name that optimize did not create is the
# user's: the script exits non-zero and leaves it as it is.
#
# lightweight: a deliberate no-op. No branch, no worktree, and nothing under
# optimize-worktrees/ is created — the rewrite is built later as unreferenced
# commit objects via plumbing, so there is nothing to scaffold here.
#
# Stdin: previous node's stdout, re-emitted verbatim so the chain still sees the
#        resolved target ref.
# Stdout: stdin passed through verbatim.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_optimize-common.sh
source "${SCRIPT_DIR}/_optimize-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: create-side-branch.sh

Creates the "<source>-optimize" branch in a dedicated scratch worktree. Reads
context from the shared optimize.state file.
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

if [[ -z "${SOURCE_BRANCH:-}" || -z "${SOURCE_REF:-}" ]]; then
    echo "ERROR: SOURCE_BRANCH/SOURCE_REF not set in '${STATE_FILE}'." >&2
    exit 1
fi

if [[ "${STRATEGY:-worktree-isolated}" == "lightweight" ]]; then
    echo "Lightweight strategy: no scratch worktree or side branch created; the rewrite is built as unreferenced commit objects." >&2

    if [[ -n "${PASS_THROUGH}" ]]; then
        printf '%s' "${PASS_THROUGH}"
    fi
    exit 0
fi

TEMP_BRANCH="${SOURCE_BRANCH}-optimize"

# The scratch worktree sits alongside the common git dir so it never lands
# inside the caller's working tree. A name keyed on the source branch keeps it
# discoverable.
WORKTREE_DIR=$(scratch_worktree_path "${TEMP_BRANCH}")

# check-preconditions.sh refuses this already; the branch can have been
# created since.
if scratch_name_is_taken "${TEMP_BRANCH}" "${WORKTREE_DIR}"; then
    report_scratch_name_taken "ERROR" "${TEMP_BRANCH}"
    exit 1
fi

# A leftover "${TEMP_BRANCH}" branch and/or scratch worktree means a PRIOR run
# failed/aborted/timed out before cleanup-side-branch ran. Those artifacts are
# throwaways, so reclaim (discard) them before creating fresh — otherwise the
# failed run would permanently brick every subsequent run here. The reclaim is
# a no-op on a clean repo.
if git show-ref --verify --quiet "refs/heads/${TEMP_BRANCH}" || [[ -e "${WORKTREE_DIR}" ]]; then
    echo "Reclaiming leftover scratch artifacts from a prior run ('${TEMP_BRANCH}')." >&2
    reclaim_scratch_artifacts "${TEMP_BRANCH}" "${WORKTREE_DIR}"
fi

mkdir -p "$(dirname "${WORKTREE_DIR}")"

# Create the branch + its isolated worktree in one step, based on the source
# branch tip. The caller's tree is not switched.
git worktree add -b "${TEMP_BRANCH}" "${WORKTREE_DIR}" "${SOURCE_REF}" >&2

{
    printf 'TEMP_BRANCH=%q\n' "${TEMP_BRANCH}"
    printf 'WORKTREE_DIR=%q\n' "${WORKTREE_DIR}"
} >>"${STATE_FILE}"

echo "Created scratch worktree '${WORKTREE_DIR}' on branch '${TEMP_BRANCH}' (from ${SOURCE_REF})." >&2

if [[ -n "${PASS_THROUGH}" ]]; then
    printf '%s' "${PASS_THROUGH}"
fi
