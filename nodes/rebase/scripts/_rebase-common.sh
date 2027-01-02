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

# Shared helpers for the rebase node scripts. Sourced, not executed. The
# rebase runs in the caller's own checkout, and other steps, an agent and
# sometimes an approval lie between the first step and the last. So every step
# looks at the checkout again before it acts, with what is defined here:
#   - the file in which the first step records what the run started from
#   - detection of a git operation in progress in a working tree
#   - the name of what a working tree has checked out, for messages
#
# No `set -e` here; callers own their own shell options.

# Absolute path of the file that records the run for the working tree at
# <directory>. It sits in that working tree's own git directory, so a run in a
# linked worktree and a run in the main checkout do not share it.
#
# Args: $1 = working tree path.
rebase_state_file() {
    local directory="$1"
    local git_dir
    git_dir=$(git -C "${directory}" rev-parse --absolute-git-dir)
    printf '%s/artalized-rebase.state\n' "${git_dir}"
}

# Print the name of the git operation that is in progress in the working tree
# at <directory>, or nothing when there is none. The rebase switches branches
# in that working tree, which cancels a cherry-pick or a revert, and its own
# `git rebase --abort` would abort a rebase the caller had paused there.
#
# Args: $1 = working tree path.
operation_in_progress() {
    local directory="$1"
    local git_dir
    git_dir=$(git -C "${directory}" rev-parse --absolute-git-dir)
    local operation=""

    if [[ -d "${git_dir}/rebase-merge" ]]; then
        operation="rebase"
    elif [[ -f "${git_dir}/rebase-apply/applying" ]]; then
        operation="patch series (git am)"
    elif [[ -d "${git_dir}/rebase-apply" ]]; then
        operation="rebase"
    elif [[ -f "${git_dir}/MERGE_HEAD" ]]; then
        operation="merge"
    elif git -C "${directory}" rev-parse --verify --quiet CHERRY_PICK_HEAD >/dev/null; then
        operation="cherry-pick"
    elif git -C "${directory}" rev-parse --verify --quiet REVERT_HEAD >/dev/null; then
        operation="revert"
    elif [[ -d "${git_dir}/sequencer" ]]; then
        operation="cherry-pick or revert"
    elif [[ -f "${git_dir}/BISECT_LOG" ]]; then
        operation="bisect"
    fi

    if [[ -n "${operation}" ]]; then
        printf '%s\n' "${operation}"
    fi
}

# Print what the working tree at <directory> has checked out, for a message:
# the branch name in quotes, or "a detached HEAD".
#
# Args: $1 = working tree path.
checked_out_description() {
    local directory="$1"
    local branch
    branch=$(git -C "${directory}" branch --show-current)
    if [[ -n "${branch}" ]]; then
        printf "'%s'\n" "${branch}"
    else
        printf 'a detached HEAD\n'
    fi
}
