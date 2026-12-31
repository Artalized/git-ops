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
# Pipeline node: execute-plan.
#
# Consumes the agent's commit plan and produces the atomic commits. For each group, in order, it:
#   1. isolates the group by staging ONLY that group's files, with the content that
#      `stage` recorded, so what the caller left unstaged is never committed,
#   2. commits with the group's message,
#   3. handles pre-commit hooks: when a hook exits non-zero, it re-stages the
#      group's files (formatters commonly modify then leave files unstaged),
#      except those staged in part, and
#      retries the commit once; a second failure aborts the pipeline with a
#      diagnostic naming the hook that refused and its exit code.
# Records the created short-SHAs and their messages to the shared state file for
# the summarize node.
#
# Stdin: the groups the agent recorded, [{"message": "..", "files": [..]}, ...],
#        or an object that holds them under "groups".
# Stdout: JSON {"commits_created": <int>} on success.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_commit-common.sh
source "${SCRIPT_DIR}/_commit-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: execute-plan.sh

Reads the agent's commit plan JSON on stdin and creates one atomic commit per
group, retrying once past a pre-commit hook that re-stages formatter changes.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

RAW_INPUT=$(cat || true)
if [[ -z "${RAW_INPUT}" ]]; then
    echo "ERROR: empty stdin — expected a commit plan JSON." >&2
    exit 1
fi

STATE_FILE=$(commit_state_file)
if [[ ! -f "${STATE_FILE}" ]]; then
    echo "ERROR: state file not found at '${STATE_FILE}'. check-preconditions.sh must run first." >&2
    exit 1
fi

# shellcheck disable=SC1090
source "${STATE_FILE}"

if [[ -z "${STAGED_TREE:-}" ]]; then
    echo "ERROR: STAGED_TREE not set in '${STATE_FILE}'. stage.sh must run first." >&2
    exit 1
fi

# The engine passes the recorded groups as a bare list.
INPUT=$(printf '%s' "${RAW_INPUT}" | python3 -c "
import json, sys
plan = json.load(sys.stdin)
groups = plan.get('groups') if isinstance(plan, dict) else plan
if not isinstance(groups, list):
    sys.exit(1)
print(json.dumps({'groups': groups}))
" 2>/dev/null || true)

if [[ -z "${INPUT}" ]]; then
    echo "ERROR: stdin does not contain a valid plan JSON: expected the recorded list of groups." >&2
    exit 1
fi

GROUP_COUNT=$(printf '%s' "${INPUT}" | python3 -c "
import json, sys
plan = json.loads(sys.stdin.read())
groups = plan.get('groups')
if not isinstance(groups, list) or not groups:
    raise SystemExit('plan.groups must be a non-empty array')
for idx, group in enumerate(groups):
    if not isinstance(group, dict):
        raise SystemExit(f'group {idx} is not an object')
    message = group.get('message')
    files = group.get('files')
    if not isinstance(message, str) or not message.strip():
        raise SystemExit(f'group {idx} has missing or empty message')
    if not isinstance(files, list) or not files:
        raise SystemExit(f'group {idx} has missing or empty files')
    for entry in files:
        if not isinstance(entry, str) or not entry:
            raise SystemExit(f'group {idx} contains a non-string file entry')
print(len(groups))
")

# Every `git commit` attempt's combined output is captured in a file outside the
# repository, then forwarded to stderr, so a refusal can be traced to its hook.
COMMIT_LOG=$(mktemp "${TMPDIR:-/tmp}/execute-plan-commit.XXXXXX")
MESSAGE_FILE=$(mktemp "${TMPDIR:-/tmp}/execute-plan-message.XXXXXX")
PARTIAL_FILES=$(mktemp "${TMPDIR:-/tmp}/execute-plan-partial.XXXXXX")

# When the run stops halfway, what the caller had staged and is not committed yet
# is staged again.
FINISHED=0
clean_up() {
    rm -f "${COMMIT_LOG}" "${MESSAGE_FILE}" "${PARTIAL_FILES}"
    if [[ "${FINISHED}" -eq 0 && "${STAGING_STRATEGY:-}" == "pre-staged" ]]; then
        git read-tree "${STAGED_TREE}" || true
    fi
}
trap clean_up EXIT

# Run `git commit` once with the group's message. Returns git's exit status.
attempt_commit() {
    local message="$1"
    local status=0
    git commit -m "${message}" >"${COMMIT_LOG}" 2>&1 || status=$?
    cat "${COMMIT_LOG}" >&2
    return "${status}"
}

# Print "<hook id> <exit code>" for each failing hook in pre-commit framework
# output (`- hook id: <id>` followed by `- exit code: <n>`).
framework_failures() {
    awk '
        /^- hook id: / { hook_id = substr($0, length("- hook id: ") + 1) }
        /^- exit code: / && hook_id != "" {
            print hook_id, substr($0, length("- exit code: ") + 1)
            hook_id = ""
        }
    ' "${COMMIT_LOG}"
}

# True when an executable hook of the given name exists (honours core.hooksPath).
hook_installed() {
    local hook_path
    hook_path=$(git rev-parse --git-path "hooks/$1")
    [[ -x "${hook_path}" ]]
}

# Run an installed git hook directly and print its exit code. Prints nothing
# when the hook is not installed.
plain_hook_exit_code() {
    local hook_name="$1"
    shift
    local status=0
    if hook_installed "${hook_name}"; then
        git hook run --ignore-missing "${hook_name}" -- "$@" >&2 || status=$?
        printf '%s\n' "${status}"
    fi
}

# Report why the final commit attempt for a group failed, naming the refusing
# hook and its exit code; falls back to a generic message when no hook is found.
report_commit_failure() {
    local idx="$1"
    local message="$2"
    local reported=0
    local hook_id exit_code

    while read -r hook_id exit_code; do
        echo "ERROR: commit for group ${idx} ('${message}') refused by hook '${hook_id}' (exit code ${exit_code})." >&2
        reported=1
    done < <(framework_failures)

    if [[ "${reported}" -eq 0 ]]; then
        exit_code=$(plain_hook_exit_code pre-commit)
        if [[ -n "${exit_code}" && "${exit_code}" != "0" ]]; then
            hook_id="pre-commit"
        else
            printf '%s\n' "${message}" >"${MESSAGE_FILE}"
            exit_code=$(plain_hook_exit_code commit-msg "${MESSAGE_FILE}")
            hook_id="commit-msg"
        fi
        if [[ -n "${exit_code}" && "${exit_code}" != "0" ]]; then
            echo "ERROR: commit for group ${idx} ('${message}') refused by hook '${hook_id}' (exit code ${exit_code})." >&2
            reported=1
        fi
    fi

    if [[ "${reported}" -eq 0 ]]; then
        echo "ERROR: 'git commit' failed for group ${idx} ('${message}') after a hook retry." >&2
    fi
}

# Files whose content on disk differs from what is to be committed: a retry must not
# stage them again, because that would add what the caller left out.
git read-tree "${STAGED_TREE}"
git update-index -q --refresh >/dev/null || true
git -c core.quotepath=off diff --name-only >"${PARTIAL_FILES}"
git reset -q HEAD -- . >&2 || git reset -q >&2

# Commit one group at a time, isolating each group's files.
COMMITS_CREATED=0
CREATED_SHAS=""
for ((idx = 0; idx < GROUP_COUNT; idx++)); do
    MESSAGE=$(printf '%s' "${INPUT}" | python3 -c "
import json, sys
plan = json.loads(sys.stdin.read())
print(plan['groups'][${idx}]['message'])
")
    FILES=$(printf '%s' "${INPUT}" | python3 -c "
import json, sys
plan = json.loads(sys.stdin.read())
for entry in plan['groups'][${idx}]['files']:
    print(entry)
")

    # Isolate: stage ONLY this group's files.
    while IFS= read -r file_entry; do
        if [[ -z "${file_entry}" ]]; then
            continue
        fi
        if ! git --literal-pathspecs restore --staged --source="${STAGED_TREE}" -- "${file_entry}" >&2; then
            echo "ERROR: cannot stage '${file_entry}' for group ${idx}: it is not among the changes to commit." >&2
            exit 1
        fi
    done <<<"${FILES}"

    # Commit; on a pre-commit-hook failure re-stage the group's files (a
    # formatter that rewrote them leaves them unstaged) and retry once.
    if ! attempt_commit "${MESSAGE}"; then
        echo "Commit for group ${idx} failed on first attempt (likely a pre-commit hook re-formatted files); re-staging and retrying once." >&2
        while IFS= read -r file_entry; do
            if [[ -z "${file_entry}" ]]; then
                continue
            fi
            if ! grep -Fxq -- "${file_entry}" "${PARTIAL_FILES}"; then
                git --literal-pathspecs add -- "${file_entry}" >&2 || true
            fi
        done <<<"${FILES}"
        if ! attempt_commit "${MESSAGE}"; then
            report_commit_failure "${idx}" "${MESSAGE}"
            exit 1
        fi
    fi

    SHORT_SHA=$(git rev-parse --short HEAD)
    CREATED_SHAS+="${SHORT_SHA}"$'\t'"${MESSAGE}"$'\n'
    COMMITS_CREATED=$((COMMITS_CREATED + 1))
done

# The commit list is tab-separated "<sha>\t<subject>" lines. It is persisted
# base64-encoded on a single line so the shared state file stays a plain,
# re-sourceable KEY=value document (a raw multi-line value cannot be `source`d).
# Downstream nodes decode CREATED_COMMITS_B64 with `base64 --decode`.
CREATED_COMMITS_B64=$(printf '%s' "${CREATED_SHAS}" | base64 | tr -d '\n')
{
    printf 'COMMITS_CREATED=%s\n' "${COMMITS_CREATED}"
    printf 'CREATED_COMMITS_B64=%s\n' "${CREATED_COMMITS_B64}"
} >>"${STATE_FILE}"
FINISHED=1

printf '{"commits_created": %d}\n' "${COMMITS_CREATED}"
