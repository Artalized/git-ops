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
# Pipeline node: stage.
#
# Applies the staging strategy selected by check-preconditions
# and gathers the diff context the agent node needs to
# cluster the changes into atomic logical groups:
#   - `pre-staged`: leave the caller's staged set exactly as-is (respect a
#     deliberate partial stage); the unstaged/untracked files are untouched.
#   - `stage-all`: `git add -A` so every modified/untracked file is in scope.
# It then records the authoritative list of staged files and unstages them again
# so the downstream execute-plan node owns staging per group. The set of files
# and the diff are emitted as JSON for the agent.
#
# Stdin: previous node's routing token (ignored; the state file carries context).
# Stdout: JSON {"files": [..], "user_message": "..", "diff": ".."} for the agent.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_commit-common.sh
source "${SCRIPT_DIR}/_commit-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: stage.sh

Applies the staging strategy from the shared commit.state file and emits the
staged file list plus the diff as JSON for the agent-plan node.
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

if [[ -z "${STAGING_STRATEGY:-}" ]]; then
    echo "ERROR: STAGING_STRATEGY not set in '${STATE_FILE}'." >&2
    exit 1
fi

# Apply the strategy. With `stage-all` we add everything; with `pre-staged` the
# caller's staged set is already the intended scope, so we add nothing new.
if [[ "${STAGING_STRATEGY}" == "stage-all" ]]; then
    git add -A >&2
fi

# The staged set is now the authoritative commit scope, whichever strategy ran.
# Both names of a renamed file are listed, so that its old one is removed too.
FILES=$(git -c core.quotepath=off diff --cached --no-renames --name-only)
if [[ -z "${FILES}" ]]; then
    echo "ERROR: nothing staged after applying strategy '${STAGING_STRATEGY}'." >&2
    exit 1
fi

# Capture the staged diff for the agent BEFORE unstaging.
DIFF=$(git diff --cached)

# Keep exactly what is staged now: a file may be staged in part, and it may be
# edited while the agent works. execute-plan commits from this snapshot.
STAGED_TREE=$(git write-tree)
printf 'STAGED_TREE=%s\n' "${STAGED_TREE}" >>"${STATE_FILE}"

# Unstage so execute-plan can stage each group in isolation (atomic-commit
# boundaries are owned per group downstream). The authoritative scope is carried
# to the agent in the emitted JSON below, so it need not persist to the sourced
# state file (which must stay a plain KEY=value document).
# The caller's own selection stays staged until then, so a run that stops here
# does not lose it.
if [[ "${STAGING_STRATEGY}" == "stage-all" ]]; then
    git reset -q HEAD -- . >&2 || git reset -q >&2
fi

# Emit the agent's context: the exact file list, the user-supplied wording (may
# be empty), and the diff. Built with python3 so all values are JSON-safe.
FILES="${FILES}" USER_MESSAGE="${USER_MESSAGE:-}" DIFF="${DIFF}" python3 -c '
import json, os
files = [line for line in os.environ["FILES"].splitlines() if line.strip()]
print(json.dumps({
    "files": files,
    "user_message": os.environ.get("USER_MESSAGE", ""),
    "diff": os.environ.get("DIFF", ""),
}))
'
