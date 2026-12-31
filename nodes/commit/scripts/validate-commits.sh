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
# Pipeline node: validate-commits.
#
# Verifies every NEW commit created by execute-plan follows the conventional-
# commit format (the commit-standards.md single source of truth). The set of new
# commits is exactly the short-SHAs execute-plan recorded in the shared state
# file, so validation is precise regardless of the branch's prior history. Emits
# a per-commit error report and fails the pipeline on any violation.
#
# Then decides whether the commits can be pushed. They cannot during a rebase, on
# a detached HEAD, without an `origin`, or from the sandbox to an `https` address.
# The reason goes to the shared state file, for the summary.
#
# Stdin: ignored.
# Outputs: `can_push` and `branch`, as JSON in ${ARTALIZED_OUTPUT_FILE}. Error
#         report on stderr + non-zero exit on any violation.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_commit-common.sh
source "${SCRIPT_DIR}/_commit-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: validate-commits.sh

Validates every commit recorded by execute-plan against the conventional-commit
format. Reads context from the shared commit.state file.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

cat >/dev/null || true

STATE_FILE=$(commit_state_file)
if [[ ! -f "${STATE_FILE}" ]]; then
    echo "ERROR: state file not found at '${STATE_FILE}'. check-preconditions.sh must run first." >&2
    exit 1
fi

# shellcheck disable=SC1090
source "${STATE_FILE}"

if [[ -z "${CREATED_COMMITS_B64:-}" ]]; then
    echo "ERROR: no commits recorded by execute-plan — nothing to validate." >&2
    exit 1
fi

# Decode the base64-packed "<sha>\t<subject>" lines execute-plan recorded.
CREATED_COMMITS=$(printf '%s' "${CREATED_COMMITS_B64}" | base64 --decode)

# Conventional Commits subject: <type>(<scope>)?!?: <description>. The type set
# mirrors commit-standards.md.
CONV_RE='^(build|chore|ci|docs|feat|fix|perf|refactor|revert|style|test)(\([^)]+\))?!?: .+'

INVALID=0
COUNT=0
while IFS=$'\t' read -r sha subject; do
    if [[ -z "${sha}" ]]; then
        continue
    fi
    COUNT=$((COUNT + 1))
    if [[ ! "${subject}" =~ ${CONV_RE} ]]; then
        echo "INVALID: ${sha} — '${subject}'" >&2
        INVALID=$((INVALID + 1))
    fi
done <<<"${CREATED_COMMITS}"

if [[ "${INVALID}" -gt 0 ]]; then
    echo "ERROR: ${INVALID} of ${COUNT} new commit(s) violate Conventional Commits format. Expected '<type>(<scope>)?: <description>'." >&2
    exit 1
fi

echo "All ${COUNT} new commit(s) satisfy Conventional Commits format." >&2

BRANCH=$(git branch --show-current)
# The checks of check-preconditions, such as the main branch rule, hold for one branch only.
if [[ -n "${BRANCH}" && "${BRANCH}" != "${CURRENT_BRANCH}" ]]; then
    echo "ERROR: the run started on '${CURRENT_BRANCH:-no branch}' and is now on '${BRANCH}'. Nothing is pushed." >&2
    exit 1
fi
if [[ "$(rebase_in_progress)" -eq 1 ]]; then
    OBSTACLE="rebase-in-progress"
elif [[ -z "${BRANCH}" ]]; then
    OBSTACLE="detached-head"
else
    OBSTACLE=$(python3 "${SCRIPT_DIR}/../../../scripts/origin.py")
fi

CAN_PUSH=true
if [[ -n "${OBSTACLE}" ]]; then
    CAN_PUSH=false
    printf 'PUSH_DISPOSITION=%s\n' "skipped-${OBSTACLE}" >>"${STATE_FILE}"
    echo "The commits are not pushed: ${OBSTACLE}." >&2
fi

if [[ -n "${ARTALIZED_OUTPUT_FILE:-}" ]]; then
    CAN_PUSH="${CAN_PUSH}" BRANCH="${BRANCH}" python3 -c '
import json, os
outputs = {"can_push": os.environ["CAN_PUSH"] == "true", "branch": os.environ["BRANCH"]}
with open(os.environ["ARTALIZED_OUTPUT_FILE"], "w", encoding="utf-8") as output_file:
    json.dump(outputs, output_file)
'
fi
