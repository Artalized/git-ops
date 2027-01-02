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
# Pipeline node: cleanup-side-branch (both strategies: worktree-isolated and
# lightweight).
#
# worktree-isolated: removes the scratch worktree (git worktree remove) and
# deletes the temporary "<source>-optimize" branch that was checked out in it.
# A branch with that name that is not checked out there is not optimize's own
# and is left as it is.
#
# lightweight: a no-op — there is no worktree or side branch to remove. The
# rewrite's commit objects (referenced only by REBUILT_HEAD in the state file)
# are simply left as unreferenced objects; nothing to reclaim here.
#
# Used on BOTH terminal paths: after apply-to-working succeeded (the applied
# path, whose downstream summarize node consumes and then deletes the shared
# state file) and after a rejected approval gate (the reject_cleanup node,
# terminal of the not-applied path — the lightweight no-op is correct there
# too, since nothing was applied and the loose commit objects are simply
# abandoned). It deliberately does NOT delete the shared state file — the
# applied path's summarize node owns that so it can still read the run
# context; on the rejected path the state file is simply left for the next
# run's check-preconditions to truncate (harmless). On any earlier failure the
# cleanup node is never reached, so the scratch worktree and temp branch (or,
# on the lightweight path, the unreferenced rewrite commits) are left in place
# for investigation (the same guarantee the source workflow gives on
# tree-integrity mismatch).
#
# Stdin: ignored.
# Stdout: a short status line.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_optimize-common.sh
source "${SCRIPT_DIR}/_optimize-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: cleanup-side-branch.sh

Removes the scratch worktree and deletes the "<source>-optimize" branch. Does not
delete the shared state file (the summarize terminal node owns that).
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

cat >/dev/null || true

STATE_FILE=$(optimize_state_file)
if [[ ! -f "${STATE_FILE}" ]]; then
    echo "ERROR: state file not found at '${STATE_FILE}'. The pipeline state is gone — refusing to guess the scratch worktree/branch." >&2
    exit 1
fi

# shellcheck disable=SC1090
source "${STATE_FILE}"

if [[ -z "${SOURCE_BRANCH:-}" ]]; then
    echo "ERROR: SOURCE_BRANCH not set in '${STATE_FILE}'." >&2
    exit 1
fi

if [[ "${STRATEGY:-worktree-isolated}" == "lightweight" ]]; then
    echo "Lightweight strategy: nothing to clean — no worktree or side branch was ever created." >&2
else
    TEMP_BRANCH="${TEMP_BRANCH:-${SOURCE_BRANCH}-optimize}"

    # Decided before the worktree is removed, because the worktree is what
    # proves that the branch is optimize's own.
    BRANCH_IS_OWN="false"
    if scratch_branch_is_own "${TEMP_BRANCH}" "${WORKTREE_DIR:-$(scratch_worktree_path "${TEMP_BRANCH}")}"; then
        BRANCH_IS_OWN="true"
    fi

    # Remove the scratch worktree first — git refuses to delete a branch that is
    # still checked out in a worktree, so order matters.
    if [[ -n "${WORKTREE_DIR:-}" && -e "${WORKTREE_DIR}" ]]; then
        git worktree remove --force "${WORKTREE_DIR}" >&2
        echo "Removed scratch worktree '${WORKTREE_DIR}'." >&2
    else
        # Prune stale administrative entries in case the directory was removed
        # out-of-band; harmless when there is nothing to prune.
        git worktree prune >&2 || true
    fi

    if ! git show-ref --verify --quiet "refs/heads/${TEMP_BRANCH}"; then
        echo "WARNING: branch '${TEMP_BRANCH}' does not exist; nothing to delete." >&2
    elif [[ "${BRANCH_IS_OWN}" != "true" ]]; then
        echo "WARNING: branch '${TEMP_BRANCH}' is not checked out in optimize's scratch worktree; it is left as it is." >&2
    else
        git branch -D "${TEMP_BRANCH}" >&2
        echo "Deleted side branch '${TEMP_BRANCH}'." >&2
    fi
fi

echo "cleaned"
