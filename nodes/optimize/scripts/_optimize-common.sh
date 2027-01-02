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
# Shared helpers for the optimize node scripts, which build the rewritten
# history outside the caller's working tree. Sourced — not executed. Provides:
#   - the shared state-file path (anchored to the repository's COMMON git dir so
#     every node, whether running from the caller's tree or the scratch
#     worktree, reads/writes the same file)
#   - target-ref resolution that tolerates a repository with no `origin` remote
#   - a checked-out-elsewhere guard
#   - detection of a git operation in progress on a branch
#
# No `set -e` here; callers own their own shell options.

# Absolute path to the shared optimize state file. Anchored to the common git
# dir so the value is stable regardless of which worktree the caller is in.
optimize_state_file() {
    local common_dir
    common_dir=$(git rev-parse --path-format=absolute --git-common-dir)
    printf '%s/optimize.state\n' "${common_dir}"
}

# Resolve the ref to optimize a branch against. Prefers the remote-tracking
# `origin/<target>` when it exists (the historical behaviour); falls back to
# the local `<target>` branch when no such remote ref is present (e.g. a
# sandbox or any repository with no `origin` remote). Prints the resolved ref
# name on stdout; returns non-zero when neither exists.
resolve_target_ref() {
    local target="$1"
    if git rev-parse --verify --quiet "refs/remotes/origin/${target}" >/dev/null; then
        printf 'origin/%s\n' "${target}"
        return 0
    fi
    if git rev-parse --verify --quiet "refs/heads/${target}" >/dev/null; then
        printf '%s\n' "${target}"
        return 0
    fi
    return 1
}

# Resolve the source branch's starting ref. Prefers the local branch; falls
# back to the remote-tracking ref. Prints the resolved ref on stdout; returns
# non-zero when neither exists.
resolve_source_ref() {
    local source="$1"
    if git rev-parse --verify --quiet "refs/heads/${source}" >/dev/null; then
        printf '%s\n' "${source}"
        return 0
    fi
    if git rev-parse --verify --quiet "refs/remotes/origin/${source}" >/dev/null; then
        printf 'origin/%s\n' "${source}"
        return 0
    fi
    return 1
}

# Print the worktree path that currently has <branch> checked out, or nothing
# when the branch is not checked out in any worktree. Used to detect and refuse
# operations that would collide with a linked worktree.
worktree_holding_branch() {
    local branch="$1"
    git worktree list --porcelain | python3 -c '
import sys
branch = sys.argv[1]
path = None
for line in sys.stdin:
    line = line.rstrip("\n")
    if line.startswith("worktree "):
        path = line[len("worktree "):]
    elif line == "branch refs/heads/%s" % branch:
        print(path)
        break
' "${branch}"
}

# Absolute path of the caller's own worktree top level (the working tree the
# pipeline scripts run in). Used to distinguish "source branch is checked out in
# MY tree" (allowed — apply moves only the ref) from "checked out in ANOTHER
# worktree" (refused).
caller_worktree_path() {
    git rev-parse --show-toplevel
}

# Print the name of the git operation that is in progress on <branch> in the
# working tree at <worktree>, or nothing when there is none. A merge, a
# cherry-pick, a revert and `git am` work on the branch that is checked out. A
# rebase and a bisect detach HEAD, so the branch they work on is read from
# what they recorded when they started. Moving the branch while one of them is
# open would leave it pointing at history that is no longer on the branch.
# A bisect of <branch> is reported first: another operation can be stopped on
# top of the HEAD it detached, and would otherwise hide it.
#
# Args: $1 = working tree path, $2 = branch name.
operation_in_progress_on_branch() {
    local worktree="$1"
    local branch="$2"
    local git_dir
    git_dir=$(git -C "${worktree}" rev-parse --absolute-git-dir)
    local bisect_branch
    bisect_branch=$(cat "${git_dir}/BISECT_START" 2>/dev/null || true)
    if [[ -f "${git_dir}/BISECT_LOG" && "${bisect_branch#refs/heads/}" == "${branch}" ]]; then
        printf 'bisect\n'
        return 0
    fi
    local operation=""
    local operation_branch
    operation_branch=$(git -C "${worktree}" branch --show-current)

    if [[ -d "${git_dir}/rebase-merge" ]]; then
        operation="rebase"
        operation_branch=$(cat "${git_dir}/rebase-merge/head-name" 2>/dev/null || true)
    elif [[ -f "${git_dir}/rebase-apply/head-name" ]]; then
        operation="rebase"
        operation_branch=$(cat "${git_dir}/rebase-apply/head-name")
    elif [[ -d "${git_dir}/rebase-apply" ]]; then
        operation="patch series (git am)"
    elif [[ -f "${git_dir}/MERGE_HEAD" ]]; then
        operation="merge"
    elif git -C "${worktree}" rev-parse --verify --quiet CHERRY_PICK_HEAD >/dev/null; then
        operation="cherry-pick"
    elif git -C "${worktree}" rev-parse --verify --quiet REVERT_HEAD >/dev/null; then
        operation="revert"
    elif [[ -d "${git_dir}/sequencer" ]]; then
        operation="cherry-pick or revert"
    fi

    operation_branch="${operation_branch#refs/heads/}"
    if [[ -n "${operation}" && "${operation_branch}" == "${branch}" ]]; then
        printf '%s\n' "${operation}"
    fi
}

# Reclaim a leftover scratch worktree + temp branch from a PRIOR optimize run
# that failed/aborted/timed out before cleanup ran. The scratch worktree and
# `<source>-optimize` branch are throwaways — a stale leftover is always safe
# to discard. Without this a failed run permanently bricks every subsequent run
# at create-side-branch ("branch already exists"), masked as subprocess_died.
# Idempotent: a no-op when nothing is left over.
#
# Args: $1 = temp branch name, $2 = scratch worktree path.
reclaim_scratch_artifacts() {
    local temp_branch="$1"
    local worktree_dir="$2"

    # Drop the registered worktree (handles the case where the source branch is
    # still checked out there, which would otherwise block the branch delete).
    if git worktree list --porcelain | grep -qxF "worktree ${worktree_dir}"; then
        git worktree remove --force "${worktree_dir}" >&2 || true
    fi
    # Clear any administrative entry for a worktree whose directory vanished
    # out-of-band, then remove a stale directory left on disk.
    git worktree prune >&2 || true
    if [[ -e "${worktree_dir}" ]]; then
        rm -rf "${worktree_dir}" >&2 || true
    fi
    # Finally drop the leftover branch itself.
    if git show-ref --verify --quiet "refs/heads/${temp_branch}"; then
        git branch -D "${temp_branch}" >&2 || true
    fi
}
