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
# Pipeline node: apply-to-working (arch-002 worktree-isolated redesign;
# REQ-PACK-015 lightweight strategy).
#
# Runs after the merge-approval gate (auto or HITL). Resolves the optimized
# commit per strategy — worktree-isolated reads it off the scratch worktree's
# branch tip, lightweight reads it straight from REBUILT_HEAD — then both
# strategies share, unchanged, the same two-branch apply: moves the SOURCE
# branch ref to the optimized commit WITHOUT checking it out
# (`git branch -f <source> <optimized-sha>`), or fast-forwards the caller's own
# tree in place when the source branch is checked out there. git refuses the
# ref move when <source> is checked out in another worktree, so a conflicting
# checkout surfaces cleanly instead of being silently hijacked — this refusal
# is strategy-independent and is the second line of defence behind
# check-preconditions.sh's own checked-out-elsewhere guard.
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

if [[ "${SOURCE_IN_CALLER_TREE:-0}" == "1" ]]; then
    # The source branch is checked out in the caller's OWN tree (they asked to
    # optimize the branch they are standing on). `git branch -f` would refuse a
    # checked-out branch, so fast-forward the caller's tree instead. The
    # optimized tree is content-identical to the pre-optimization tree (the
    # non-bypassable verify-tree-integrity gate guarantees it), so this updates
    # the branch pointer + index without changing any working-tree file.
    if [[ -z "${CALLER_WT:-}" ]]; then
        echo "ERROR: CALLER_WT not set in state; cannot fast-forward the caller's tree." >&2
        exit 1
    fi
    if ! git -C "${CALLER_WT}" reset --hard "${OPTIMIZED_SHA}" >&2; then
        echo "ERROR: failed to reset the caller's tree at '${CALLER_WT}' to the optimized commit." >&2
        exit 1
    fi
    echo "Fast-forwarded the caller's branch '${SOURCE_BRANCH}' to optimized commit ${OPTIMIZED_SHA}; working-tree content unchanged." >&2
else
    # The source branch is NOT checked out anywhere: move the ref WITHOUT a
    # checkout. git refuses this if the branch is checked out in a worktree, so
    # a concurrent checkout that appeared mid-run surfaces cleanly rather than
    # being hijacked.
    if ! git branch -f "${SOURCE_BRANCH}" "${OPTIMIZED_SHA}" >&2; then
        echo "ERROR: failed to move '${SOURCE_BRANCH}' to the optimized commit. It may be checked out in another worktree." >&2
        exit 1
    fi
    echo "Moved '${SOURCE_BRANCH}' to optimized commit ${OPTIMIZED_SHA} (from '${TEMP_BRANCH:-lightweight rewrite}'); caller's working tree untouched." >&2
fi

echo "applied"
