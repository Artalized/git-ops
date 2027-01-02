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
# Pipeline node: apply-to-working (both strategies: worktree-isolated and
# lightweight).
#
# Runs after the merge-approval gate (auto or HITL). Resolves the optimized
# commit per strategy — worktree-isolated reads it off the scratch worktree's
# branch tip, lightweight reads it straight from REBUILT_HEAD — then both
# strategies share the same apply. It moves the SOURCE branch ref to the
# optimized commit and never writes a file or the index of the caller's tree:
#   - it stops when the source branch is no longer at the commit the run
#     started from, or when a merge, rebase, cherry-pick, revert or bisect is
#     in progress on it in the caller's tree;
#   - when the source branch is checked out in the caller's own tree, it moves
#     the ref with `git update-ref`, which succeeds only while the branch is
#     still at that commit. The optimized commit holds the same files, so the
#     caller's uncommitted changes, staged or not, stay exactly as they are;
#   - otherwise it moves the ref with `git branch -f <source> <optimized-sha>`.
#     git refuses that when <source> is in use in another worktree, so a
#     conflicting checkout surfaces cleanly instead of being silently hijacked
#     — the second line of defence behind check-preconditions.sh's own
#     checked-out-elsewhere guard.
# The scratch worktree (worktree-isolated only) is NOT removed here —
# cleanup-side-branch.sh owns that so cleanup only runs once apply has
# succeeded.
#
# Stdin: ignored (consumed and discarded).
# Stdout: a short status line.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_optimize-common.sh
source "${SCRIPT_DIR}/_optimize-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: apply-to-working.sh

Moves the source branch ref to the optimized commit without checking it out.
Reads context from the shared optimize.state file.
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

if [[ -z "${SOURCE_BRANCH:-}" ]]; then
    echo "ERROR: SOURCE_BRANCH not set in '${STATE_FILE}'." >&2
    exit 1
fi

if [[ "${STRATEGY:-worktree-isolated}" == "lightweight" ]]; then
    if [[ -z "${REBUILT_HEAD:-}" ]] || ! git rev-parse --verify --quiet "${REBUILT_HEAD}^{commit}" >/dev/null; then
        echo "ERROR: REBUILT_HEAD not set or does not resolve to a commit in '${STATE_FILE}'. execute-plan.sh must run first." >&2
        exit 1
    fi

    OPTIMIZED_SHA="${REBUILT_HEAD}"
else
    if [[ -z "${WORKTREE_DIR:-}" ]]; then
        echo "ERROR: WORKTREE_DIR not set in '${STATE_FILE}'. create-side-branch.sh must run first." >&2
        exit 1
    fi

    TEMP_BRANCH="${TEMP_BRANCH:-${SOURCE_BRANCH}-optimize}"

    # Resolve the optimized commit from the scratch worktree's branch tip.
    OPTIMIZED_SHA=$(git -C "${WORKTREE_DIR}" rev-parse HEAD)
    if [[ -z "${OPTIMIZED_SHA}" ]]; then
        echo "ERROR: failed to resolve the optimized commit in '${WORKTREE_DIR}'." >&2
        exit 1
    fi
fi

if ! git show-ref --verify --quiet "refs/heads/${SOURCE_BRANCH}"; then
    echo "ERROR: source branch '${SOURCE_BRANCH}' no longer exists." >&2
    exit 1
fi

if [[ -z "${SOURCE_TIP:-}" ]]; then
    echo "ERROR: SOURCE_TIP not set in '${STATE_FILE}'. check-preconditions.sh must run first." >&2
    exit 1
fi

# The rewrite was built from SOURCE_TIP. A branch that has moved since then
# holds commits the rewrite does not have, so applying it would drop them.
CURRENT_TIP=$(git rev-parse "refs/heads/${SOURCE_BRANCH}^{commit}")
if [[ "${CURRENT_TIP}" != "${SOURCE_TIP}" ]]; then
    echo "ERROR: '${SOURCE_BRANCH}' moved while optimize ran (it was at ${SOURCE_TIP}, it is now at ${CURRENT_TIP}), so the optimized history was not applied." >&2
    echo "Your branch and your files are unchanged. Run optimize again." >&2
    exit 1
fi

# Look at the caller's tree as it is NOW, not as check-preconditions.sh found
# it: the caller may have switched branches or started an operation since.
CALLER_WT_NOW=$(caller_worktree_path)
OPERATION=$(operation_in_progress_on_branch "${CALLER_WT_NOW}" "${SOURCE_BRANCH}")
if [[ -n "${OPERATION}" ]]; then
    echo "ERROR: a ${OPERATION} is in progress on '${SOURCE_BRANCH}' in '${CALLER_WT_NOW}', so the optimized history was not applied." >&2
    echo "Your branch and your files are unchanged. Finish or abort it, then run optimize again." >&2
    exit 1
fi

HOLDING_WT=$(worktree_holding_branch "${SOURCE_BRANCH}")
if [[ "${HOLDING_WT}" == "${CALLER_WT_NOW}" ]]; then
    # The source branch is checked out in the caller's OWN tree (they asked to
    # optimize the branch they are standing on). Only the branch ref moves. No
    # file and no index entry is written, so changes the caller has not
    # committed, staged or not, stay exactly as they are: the optimized commit
    # holds the same files as the commit the branch was at, which is checked
    # here once more because everything the caller keeps depends on it.
    if [[ "$(git rev-parse "${OPTIMIZED_SHA}^{tree}")" != "$(git rev-parse "${SOURCE_TIP}^{tree}")" ]]; then
        echo "ERROR: the optimized commit ${OPTIMIZED_SHA} does not hold the same files as '${SOURCE_BRANCH}', so it was not applied." >&2
        echo "Your branch and your files are unchanged." >&2
        exit 1
    fi
    # The third argument makes git refuse the move when the branch is no
    # longer at SOURCE_TIP, so a commit made in this very moment is not lost.
    if ! git update-ref -m "optimize: rewrite history" "refs/heads/${SOURCE_BRANCH}" "${OPTIMIZED_SHA}" "${SOURCE_TIP}" >&2; then
        echo "ERROR: failed to move '${SOURCE_BRANCH}' to the optimized commit. Your branch and your files are unchanged. Run optimize again." >&2
        exit 1
    fi
    echo "Moved '${SOURCE_BRANCH}' to optimized commit ${OPTIMIZED_SHA}; the files and the index of '${CALLER_WT_NOW}' were not touched, uncommitted changes included." >&2
else
    # The source branch is NOT checked out in the caller's tree: move the ref
    # WITHOUT a checkout. git refuses this if the branch is in use in a
    # worktree, so a concurrent checkout that appeared mid-run surfaces cleanly
    # rather than being hijacked.
    # `branch -f` cannot compare the old value, so the tip is read once more
    # directly before it.
    if [[ "$(git rev-parse "refs/heads/${SOURCE_BRANCH}^{commit}")" != "${SOURCE_TIP}" ]]; then
        echo "ERROR: '${SOURCE_BRANCH}' moved while optimize ran, so the optimized history was not applied." >&2
        echo "Your branch and your files are unchanged. Run optimize again." >&2
        exit 1
    fi
    if ! git branch -f "${SOURCE_BRANCH}" "${OPTIMIZED_SHA}" >&2; then
        echo "ERROR: failed to move '${SOURCE_BRANCH}' to the optimized commit. It may be checked out in another worktree." >&2
        exit 1
    fi
    echo "Moved '${SOURCE_BRANCH}' to optimized commit ${OPTIMIZED_SHA} (from '${TEMP_BRANCH:-lightweight rewrite}'); caller's working tree untouched." >&2
fi

echo "applied"
