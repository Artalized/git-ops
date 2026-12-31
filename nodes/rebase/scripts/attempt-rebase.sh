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

set -uo pipefail

# The checkout that holds the branch: the workspace, or a linked worktree inside it.
cd "${ARTALIZED_INPUT_directory}" || exit 1
TARGET_BRANCH="${ARTALIZED_INPUT_target_branch}"

# Run the rebase non-interactively. GIT_EDITOR=true prevents any editor prompt.
if GIT_EDITOR=true git rebase "origin/${TARGET_BRANCH}" >/dev/null 2>&1; then
    echo '{"status": "clean"}'
else
    git rebase --abort 2>/dev/null || true
    echo '{"status": "conflicts"}'
fi
