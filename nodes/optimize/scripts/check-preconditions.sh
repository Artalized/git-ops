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
# Pipeline node: check-preconditions (arch-002 worktree-isolated redesign).
#
# Validates the run parameters WITHOUT touching the caller's working tree. The
# optimization runs in a dedicated scratch worktree (created by the next node),
# so this script never checks out the source branch in the caller's tree, no
# longer requires the caller's tree to be clean, and tolerates a repository
# with no `origin` remote:
#   - resolves source_branch to a ref (local branch preferred, origin fallback)
#   - refuses when source_branch is checked out in another linked worktree
#   - resolves the target ref (origin/<target> when present, else local <target>)
#   - confirms the source ref has commits ahead of the resolved target ref
#   - resolves and normalizes the rewrite strategy (worktree-isolated or
#     lightweight) and persists it, along with the source ref's resolved
#     commit sha, for every downstream node to branch on
#
# Stdin: JSON map {"source_branch": "<value-or-empty>",
#                  "target_branch": "<value-or-empty>", "mode": "<default|2-pass>",
#                  "strategy": "<lightweight|worktree-isolated|empty>"}
#        — the pipeline's external `inputs:` (REQ-PIPELINE-035), supplied by the
#        caller at trigger time. `source_branch` selects which branch to
#        optimize; when omitted the caller's current branch is used as the
#        source (resolved by ref, still without switching the tree). `strategy`
#        is operator configuration resolved via `${config.strategy}`, not a
#        trigger-time input.
# Stdout: the resolved target ref name on its own line (next node's stdin).
# Side effects: writes run state to the shared optimize.state file.

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=_optimize-common.sh
source "${SCRIPT_DIR}/_optimize-common.sh"

usage() {
    cat <<'EOF' >&2
Usage: check-preconditions.sh

Reads a JSON map on stdin with fields source_branch, target_branch and mode and
verifies all preconditions for the optimize pipeline without mutating the
caller's working tree. Exits non-zero on any failure.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi

INPUT=$(cat)

PARSED=$(printf '%s' "${INPUT}" | python3 -c '
import json, sys
raw = sys.stdin.read()
source = ""
target = ""
mode = ""
strategy = ""
if raw.strip():
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            source = (data.get("source_branch") or "").strip()
            target = (data.get("target_branch") or "").strip()
            mode = (data.get("mode") or "").strip()
            strategy = (data.get("strategy") or "").strip()
        else:
            target = str(data).strip()
    except (json.JSONDecodeError, ValueError):
        target = raw.strip()
print(source)
print(target)
print(mode)
print(strategy)
' 2>/dev/null)
SOURCE_FROM_INPUT=$(printf '%s\n' "${PARSED}" | sed -n '1p')
TARGET_FROM_INPUT=$(printf '%s\n' "${PARSED}" | sed -n '2p')
MODE_FROM_INPUT=$(printf '%s\n' "${PARSED}" | sed -n '3p')
STRATEGY_FROM_INPUT=$(printf '%s\n' "${PARSED}" | sed -n '4p')

# Mode validation.
MODE="${MODE_FROM_INPUT:-default}"
case "${MODE}" in
    default|2-pass) ;;
    *)
        echo "PRECONDITION FAILED: mode must be 'default' or '2-pass', got '${MODE}'." >&2
        exit 1
        ;;
esac

# Strategy normalization. Deliberately asymmetric with the `mode` check above,
# which hard-fails on an invalid value: `mode` selects a rewrite *semantic* the
# caller asked for, so guessing would silently do the wrong thing, while
# `strategy` selects a performance-equivalent execution path whose fallback is
# the safe default, so a warning keeps the fallback visible without failing a
# run over an operator typo. An empty value is the "setting absent" case and
# must NOT warn — an unconfigured workspace is normal, not an error.
STRATEGY="${STRATEGY_FROM_INPUT:-}"
case "${STRATEGY}" in
    lightweight|worktree-isolated) ;;
    "")
        STRATEGY="worktree-isolated"
        ;;
    *)
        echo "WARNING: unrecognised strategy '${STRATEGY}'; falling back to 'worktree-isolated'." >&2
        STRATEGY="worktree-isolated"
        ;;
esac

# Best-effort remote refresh: a repository with no `origin` (or no remote at
# all) is fully supported, so a failed/absent update is non-fatal.
if git remote | grep -q .; then
    git remote update >&2 || echo "WARNING: 'git remote update' failed; continuing with local refs." >&2
fi

# Resolve the source branch. When omitted, default to the caller's current
# branch — resolved as a ref, NOT by checking it out.
if [[ -n "${SOURCE_FROM_INPUT}" ]]; then
    SOURCE_BRANCH="${SOURCE_FROM_INPUT}"
else
    SOURCE_BRANCH=$(git branch --show-current)
    if [[ -z "${SOURCE_BRANCH}" ]]; then
        echo "PRECONDITION FAILED: no source_branch given and the caller is in detached HEAD." >&2
        exit 1
    fi
fi

if ! SOURCE_REF=$(resolve_source_ref "${SOURCE_BRANCH}"); then
    echo "PRECONDITION FAILED: source branch '${SOURCE_BRANCH}' does not exist locally or on origin." >&2
    exit 1
fi

# Pin the source ref's resolved commit sha now, before any other node runs.
# This is the lightweight path's only handle on the original content — it
# never checks the source branch out, so it cannot re-derive this later from a
# HEAD.
SOURCE_TIP=$(git rev-parse "${SOURCE_REF}^{commit}")

# The rewrite happens on a fresh `<source>-optimize` branch in a scratch
# worktree, so the source branch being checked out in the CALLER's own tree is
# fine (apply will fast-forward it in place — that is the expected UX when you
# optimize the branch you are standing on). But a source branch checked out in
# a DIFFERENT linked worktree is refused: apply cannot move a ref that another
# worktree owns, and silently hijacking it is exactly the arch-002 hazard.
CALLER_WT=$(caller_worktree_path)
HOLDING_WT=$(worktree_holding_branch "${SOURCE_BRANCH}")
if [[ -n "${HOLDING_WT}" && "${HOLDING_WT}" != "${CALLER_WT}" ]]; then
    echo "PRECONDITION FAILED: source branch '${SOURCE_BRANCH}' is checked out in another worktree:" >&2
    echo "  ${HOLDING_WT}" >&2
    echo "Detach or remove that worktree before optimizing this branch." >&2
    exit 1
fi

# Record whether the source branch is the caller's current checkout so apply
# knows to fast-forward the caller's tree rather than move a detached ref.
if [[ "${HOLDING_WT}" == "${CALLER_WT}" ]]; then
    SOURCE_IN_CALLER_TREE=1
else
    SOURCE_IN_CALLER_TREE=0
fi

# Resolve the target ref, falling back to a local branch when no origin exists.
if [[ -n "${TARGET_FROM_INPUT}" ]]; then
    TARGET_BRANCH="${TARGET_FROM_INPUT}"
else
    TARGET_BRANCH=$(python3 "$(dirname "${BASH_SOURCE[0]}")/../../../scripts/mainline.py")
fi

if ! TARGET_REF=$(resolve_target_ref "${TARGET_BRANCH}"); then
    echo "PRECONDITION FAILED: target branch '${TARGET_BRANCH}' does not exist locally or on origin." >&2
    exit 1
fi

COMMITS_AHEAD=$(git rev-list --count "${TARGET_REF}..${SOURCE_REF}")
if [[ "${COMMITS_AHEAD}" -eq 0 ]]; then
    echo "PRECONDITION FAILED: '${SOURCE_BRANCH}' has no commits ahead of '${TARGET_REF}'. Nothing to optimize." >&2
    exit 1
fi

# The rewrite starts where the branch left the target. Starting at the target's
# tip would undo, in the new commits, whatever the target gained since then.
if ! BASE_COMMIT=$(git merge-base "${TARGET_REF}" "${SOURCE_REF}"); then
    echo "PRECONDITION FAILED: '${SOURCE_BRANCH}' and '${TARGET_REF}' have no common history." >&2
    exit 1
fi

STATE_FILE=$(optimize_state_file)
# Values are written with %q because the later nodes `source` this file, and a
# branch name or path may hold characters that the shell would act on.
{
    printf 'SOURCE_BRANCH=%q\n' "${SOURCE_BRANCH}"
    printf 'SOURCE_REF=%q\n' "${SOURCE_REF}"
    printf 'TARGET_BRANCH=%q\n' "${TARGET_BRANCH}"
    printf 'TARGET_REF=%q\n' "${TARGET_REF}"
    printf 'BASE_COMMIT=%s\n' "${BASE_COMMIT}"
    printf 'MODE=%s\n' "${MODE}"
    printf 'CALLER_WT=%q\n' "${CALLER_WT}"
    printf 'SOURCE_IN_CALLER_TREE=%s\n' "${SOURCE_IN_CALLER_TREE}"
    printf 'PRE_COMMITS_AHEAD=%s\n' "${COMMITS_AHEAD}"
    printf 'STRATEGY=%s\n' "${STRATEGY}"
    printf 'SOURCE_TIP=%s\n' "${SOURCE_TIP}"
} >"${STATE_FILE}"

echo "Preconditions satisfied: source='${SOURCE_BRANCH}' (ref ${SOURCE_REF}), target='${TARGET_REF}', mode='${MODE}', strategy='${STRATEGY}', commits ahead=${COMMITS_AHEAD}." >&2
echo "${TARGET_REF}"
