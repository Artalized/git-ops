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
# Shared helpers for the commit node scripts. Sourced — not executed. The
# commit pipeline decomposes the work of a commit (analyze diff ->
# group into atomic logical commits -> author conventional-commit messages ->
# commit -> push) into deterministic script nodes plus one analysis agent. These
# helpers back the deterministic phases: run state persistence, config lookups,
# the deterministic mainline guard, and rebase/detached-HEAD detection.
#
# No `set -e` here; callers own their own shell options.

# Absolute path to the shared commit state file. Anchored to the repository's
# common git dir so every node reads/writes the same file regardless of the
# worktree the caller stands in.
commit_state_file() {
    local common_dir
    common_dir=$(git rev-parse --path-format=absolute --git-common-dir)
    printf '%s/commit.state\n' "${common_dir}"
}

# Read a string key from .artalized/config.json, printing the fallback when the
# file, the key, or a parseable JSON document is absent. Never fails the caller.
# Args: $1 = key, $2 = fallback.
read_config_value() {
    local key="$1"
    local fallback="$2"
    if [[ -f ".artalized/config.json" ]]; then
        python3 -c "
import json, sys
try:
    cfg = json.load(open('.artalized/config.json'))
    value = cfg.get('${key}')
    print(value if isinstance(value, str) and value else '${fallback}')
except Exception:
    print('${fallback}')
"
    else
        printf '%s\n' "${fallback}"
    fi
}

# Detect an in-progress interactive rebase (git leaves a rebase-merge or
# rebase-apply directory under the git dir while one is underway). Prints '1'
# when a rebase is in progress, '0' otherwise.
rebase_in_progress() {
    local git_dir
    git_dir=$(git rev-parse --git-dir)
    if [[ -d "${git_dir}/rebase-merge" || -d "${git_dir}/rebase-apply" ]]; then
        printf '1\n'
    else
        printf '0\n'
    fi
}

# Detect a detached HEAD (no current branch name). Prints '1' when detached,
# '0' otherwise.
head_detached() {
    if [[ -z "$(git branch --show-current)" ]]; then
        printf '1\n'
    else
        printf '0\n'
    fi
}
