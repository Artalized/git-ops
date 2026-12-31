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
# Pipeline node: noop-end (no-op terminal).
#
# The terminal node on the `noop` route: check-preconditions found nothing to
# commit, so the pipeline ends cleanly as a no-op rather than failing.
# Synthesizes a human-readable result for the run monitor and consumes the shared
# state file.
#
# Stdin: ignored (consumed and discarded).
# Stdout: the human-readable no-op summary block.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_commit-common.sh
source "${SCRIPT_DIR}/_commit-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: noop-end.sh

Emits a human-readable summary for a commit run that found nothing to commit,
then deletes the shared commit.state file.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

cat >/dev/null || true

STATE_FILE=$(commit_state_file)
BRANCH_LABEL="<unknown>"
if [[ -f "${STATE_FILE}" ]]; then
    # shellcheck disable=SC1090
    source "${STATE_FILE}"
    BRANCH_LABEL="${CURRENT_BRANCH:-<detached>}"
fi

{
    printf 'commit: no changes to commit\n'
    printf '\n'
    printf '  Branch        : %s\n' "${BRANCH_LABEL}"
    printf '  Result        : working tree is clean — nothing was committed or pushed.\n'
}

rm -f "${STATE_FILE}"
