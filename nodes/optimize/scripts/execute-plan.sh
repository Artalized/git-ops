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
# Pipeline node: execute-plan (arch-002 worktree-isolated redesign;
# REQ-PACK-015 lightweight strategy).
#
# Consumes the optimization plan JSON produced by agent-analyze-plan and turns
# each group into one commit. The plan parsing/validation front half (stdin
# capture, reading the groups, and per-group
# structural validation) is shared between both strategies; only the
# per-group application differs.
#
# worktree-isolated: `git add <files>` + `git commit -m <message>` INSIDE the
# scratch worktree. Exits non-zero on the first failing add or commit so the
# pipeline aborts.
#
# lightweight: no working tree or index exists to add/commit into. Each group
# is instead built through git plumbing against a temporary index
# (GIT_INDEX_FILE, anchored in the common git dir next to optimize.state):
#   - `git read-tree` seeds the temp index from REBUILT_HEAD^{tree} (the tip
#     built so far).
#   - `git diff -z --name-only <rebuilt-tree> <source-tree> -- <group files>`
#     expands the group's file/directory entries into the concrete paths that
#     actually differ, NUL-delimited so directories, deletions, and paths with
#     spaces or non-ASCII bytes are all handled correctly.
#   - for each differing path, `git ls-tree -r <source-tip>` supplies the mode
#     and blob sha (preserving the executable bit and symlinks) for
#     `git update-index --add --cacheinfo`, or `--force-remove` when the path
#     was deleted.
#   - `git write-tree` + `git commit-tree` produce the group's commit, parented
#     on the previous REBUILT_HEAD.
# REBUILT_HEAD is advanced in optimize.state after every group so
# verify-tree-integrity.sh, apply-to-working.sh and summarize.sh see the
# finished tip.
#
# Stdin: the groups the agent recorded, [{"message": "...", "files": ["path", ...]}, ...],
#        or an object that holds them under "groups".
# Stdout: JSON status {"commits_created": <int>} on success, on both paths.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_optimize-common.sh
source "${SCRIPT_DIR}/_optimize-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: execute-plan.sh

Reads an optimization plan JSON on stdin and creates one commit per group inside
the scratch worktree.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

RAW_INPUT=$(cat)

if [[ -z "${RAW_INPUT}" ]]; then
    echo "ERROR: empty stdin — expected an optimization plan JSON." >&2
    exit 1
fi

STATE_FILE=$(optimize_state_file)
if [[ ! -f "${STATE_FILE}" ]]; then
    echo "ERROR: state file not found at '${STATE_FILE}'. check-preconditions.sh must run first." >&2
    exit 1
fi

# shellcheck disable=SC1090
source "${STATE_FILE}"

LIGHTWEIGHT=0
if [[ "${STRATEGY:-worktree-isolated}" == "lightweight" ]]; then
    LIGHTWEIGHT=1

    if [[ -z "${SOURCE_TIP:-}" ]]; then
        echo "ERROR: SOURCE_TIP not set in '${STATE_FILE}'. check-preconditions.sh must run first." >&2
        exit 1
    fi
    if [[ -z "${REBUILT_HEAD:-}" ]]; then
        echo "ERROR: REBUILT_HEAD not set in '${STATE_FILE}'. reset-to-target.sh must run first." >&2
        exit 1
    fi
    if [[ -z "${CALLER_WT:-}" ]]; then
        echo "ERROR: CALLER_WT not set in '${STATE_FILE}'." >&2
        exit 1
    fi

    # Pathspecs below are repo-root relative, so operate from the caller's
    # worktree top level (there is no scratch worktree on this path).
    cd "${CALLER_WT}"

    # The temporary index lives in the common git dir, next to optimize.state
    # — run-scoped state, never in the working tree or $TMPDIR. Removed on
    # every exit path, including failure.
    COMMON_DIR=$(git rev-parse --path-format=absolute --git-common-dir)
    INDEX_FILE="${COMMON_DIR}/optimize-index.tmp"
    rm -f "${INDEX_FILE}"
    trap 'rm -f "${INDEX_FILE}"' EXIT

    # Rewrite (not append) REBUILT_HEAD in the state file so a later reader
    # always finds exactly one, current value rather than relying on
    # sourcing's last-line-wins behaviour.
    persist_rebuilt_head() {
        local value="$1"
        local tmp
        tmp=$(mktemp "${STATE_FILE}.XXXXXX")
        grep -v '^REBUILT_HEAD=' "${STATE_FILE}" >"${tmp}" || true
        printf 'REBUILT_HEAD=%s\n' "${value}" >>"${tmp}"
        mv "${tmp}" "${STATE_FILE}"
    }
else
    if [[ -z "${WORKTREE_DIR:-}" ]]; then
        echo "ERROR: WORKTREE_DIR not set in '${STATE_FILE}'. create-side-branch.sh must run first." >&2
        exit 1
    fi

    cd "${WORKTREE_DIR}"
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
    for file_entry in files:
        if not isinstance(file_entry, str) or not file_entry:
            raise SystemExit(f'group {idx} contains a non-string file entry')
print(len(groups))
")

COMMITS_CREATED=0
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

    if [[ -z "${FILES}" ]]; then
        echo "ERROR: group ${idx} has no files." >&2
        exit 1
    fi

    if [[ "${LIGHTWEIGHT}" -eq 1 ]]; then
        mapfile -t GROUP_FILES <<<"${FILES}"

        GIT_INDEX_FILE="${INDEX_FILE}" git read-tree "${REBUILT_HEAD}^{tree}"

        # Expand the group's file/directory entries into the concrete paths
        # that actually differ between the rewrite base and the pinned source
        # snapshot. -z is required: without it `git diff --name-only` quotes
        # unusual paths (spaces, non-ASCII) and the loop would corrupt them.
        PATH_COUNT=0
        while IFS= read -r -d '' path; do
            PATH_COUNT=$((PATH_COUNT + 1))
            entry=$(git ls-tree -r "${SOURCE_TIP}" -- "${path}" | head -1)
            if [[ -n "${entry}" ]]; then
                # Mode is space-field 1 and the object sha is space-field 3 up
                # to the TAB — both stable even though ls-tree quotes the path.
                mode=$(printf '%s' "${entry}" | cut -d' ' -f1)
                sha=$(printf '%s' "${entry}" | cut -d' ' -f3 | cut -f1)
                GIT_INDEX_FILE="${INDEX_FILE}" git update-index --add --cacheinfo "${mode},${sha},${path}"
            else
                GIT_INDEX_FILE="${INDEX_FILE}" git update-index --force-remove -- "${path}"
            fi
        done < <(git diff -z --name-only "${REBUILT_HEAD}^{tree}" "${SOURCE_TIP}^{tree}" -- "${GROUP_FILES[@]}")

        if [[ "${PATH_COUNT}" -eq 0 ]]; then
            echo "ERROR: group ${idx} ('${MESSAGE}') expanded to no differing paths; nothing to commit." >&2
            exit 1
        fi

        TREE=$(GIT_INDEX_FILE="${INDEX_FILE}" git write-tree)
        if [[ "${TREE}" == "$(git rev-parse "${REBUILT_HEAD}^{tree}")" ]]; then
            echo "ERROR: group ${idx} ('${MESSAGE}') produced no tree change; refusing to create an empty commit." >&2
            exit 1
        fi

        REBUILT_HEAD=$(git commit-tree "${TREE}" -p "${REBUILT_HEAD}" -m "${MESSAGE}")
        persist_rebuilt_head "${REBUILT_HEAD}"
    else
        while IFS= read -r file_entry; do
            if [[ -z "${file_entry}" ]]; then
                continue
            fi
            if ! git add -- "${file_entry}" >&2; then
                echo "ERROR: 'git add ${file_entry}' failed for group ${idx}." >&2
                exit 1
            fi
        done <<<"${FILES}"

        if ! git commit -m "${MESSAGE}" >&2; then
            echo "ERROR: 'git commit' failed for group ${idx} ('${MESSAGE}')." >&2
            exit 1
        fi
    fi

    COMMITS_CREATED=$((COMMITS_CREATED + 1))
done

if [[ "${LIGHTWEIGHT}" -eq 1 ]]; then
    # Plumbing equivalent of the worktree path's trailing `git status
    # --porcelain` check: any path still differing between the finished
    # rewrite tip and the pinned source snapshot means the plan's groups did
    # not cover every changed file. This is an early, specific error for the
    # same condition the downstream tree-integrity gate would otherwise report
    # as an opaque hash mismatch — the two checks are not redundant, they fail
    # at different granularities.
    RESIDUAL=$(git diff --name-only "${REBUILT_HEAD}^{tree}" "${SOURCE_TIP}^{tree}")
    if [[ -n "${RESIDUAL}" ]]; then
        echo "ERROR: ${COMMITS_CREATED} commits created but the following paths are still unaccounted for:" >&2
        echo "${RESIDUAL}" >&2
        exit 1
    fi
else
    REMAINING=$(git status --porcelain)
    if [[ -n "${REMAINING}" ]]; then
        echo "ERROR: ${COMMITS_CREATED} commits created but the scratch worktree still has uncommitted changes:" >&2
        echo "${REMAINING}" >&2
        exit 1
    fi
fi

printf '{"commits_created": %d}\n' "${COMMITS_CREATED}"
