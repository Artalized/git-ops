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
# Pipeline node: validate-commits (arch-002 worktree-isolated redesign;
# REQ-PACK-015 lightweight strategy).
#
# The Conventional Commits walk and its validation body are shared between
# both strategies; only the commit range and the working directory differ.
#
# worktree-isolated: walks `<target-ref>..HEAD` INSIDE the scratch worktree.
#
# lightweight: there is no HEAD to walk from — a careless port would silently
# validate the caller's current branch instead of the rebuilt history, passing
# while checking nothing — so this walks `<target-ref>..<REBUILT_HEAD>`
# explicitly, from the caller's repo (no scratch worktree exists to cd into).
#
# Verifies every commit's subject line matches Conventional Commits format on
# both paths. Emits a per-commit error report and exits non-zero if any commit
# fails validation.
#
# Stdin: passed through verbatim so the downstream verify-tree-integrity node
#        still receives whatever execute-plan emitted.
# Stdout: stdin re-emitted on success; structured error report on stderr +
#         non-zero exit on failure.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_optimize-common.sh
source "${SCRIPT_DIR}/_optimize-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: validate-commits.sh

Validates every commit in <target-ref>..HEAD against Conventional Commits inside
the scratch worktree. Reads context from the shared optimize.state file.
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

if [[ -z "${TARGET_REF:-}" ]]; then
    echo "ERROR: TARGET_REF not set in '${STATE_FILE}'." >&2
    exit 1
fi

if [[ "${STRATEGY:-worktree-isolated}" == "lightweight" ]]; then
    if [[ -z "${REBUILT_HEAD:-}" ]]; then
        echo "ERROR: REBUILT_HEAD not set in '${STATE_FILE}'. execute-plan.sh must run first." >&2
        exit 1
    fi
    if [[ -z "${CALLER_WT:-}" ]]; then
        echo "ERROR: CALLER_WT not set in '${STATE_FILE}'." >&2
        exit 1
    fi

    cd "${CALLER_WT}"
    COMMIT_RANGE="${TARGET_REF}..${REBUILT_HEAD}"
else
    if [[ -z "${WORKTREE_DIR:-}" ]]; then
        echo "ERROR: WORKTREE_DIR not set in '${STATE_FILE}'. create-side-branch.sh must run first." >&2
        exit 1
    fi

    cd "${WORKTREE_DIR}"
    COMMIT_RANGE="${TARGET_REF}..HEAD"
fi

CONV_RE='^(build|chore|ci|docs|feat|fix|perf|refactor|revert|style|test)(\([^)]+\))?!?: .+'

COMMITS=$(git log "${COMMIT_RANGE}" --reverse --pretty=format:'%H%x09%s' || true)

if [[ -z "${COMMITS}" ]]; then
    echo "ERROR: no commits found in '${COMMIT_RANGE}' — nothing to validate." >&2
    exit 1
fi

INVALID=0
while IFS=$'\t' read -r sha subject; do
    if [[ -z "${sha}" ]]; then
        continue
    fi
    if [[ ! "${subject}" =~ ${CONV_RE} ]]; then
        echo "INVALID: ${sha} — '${subject}'" >&2
        INVALID=$((INVALID + 1))
    fi
done <<<"${COMMITS}"

if [[ "${INVALID}" -gt 0 ]]; then
    echo "ERROR: ${INVALID} commit(s) violate Conventional Commits format. Expected '<type>(<scope>)?: <description>'." >&2
    exit 1
fi

echo "All commits in '${COMMIT_RANGE}' satisfy Conventional Commits format." >&2

if [[ -n "${PASS_THROUGH}" ]]; then
    printf '%s' "${PASS_THROUGH}"
fi
