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

set -euo pipefail

# The checkout that holds the branch: the workspace, or a linked worktree inside it.
cd "${ARTALIZED_INPUT_directory}"

# Derive source and temp branch names from the current branch.
# We are on <source>-rebase at this point.
TEMP_BRANCH=$(git branch --show-current)
if [[ "${TEMP_BRANCH}" != *"-rebase" ]]; then
    echo "ERROR: expected to be on a '*-rebase' branch, got '${TEMP_BRANCH}'." >&2
    exit 1
fi
SOURCE_BRANCH="${TEMP_BRANCH%-rebase}"

# Apply the rebased state to the working branch.
git checkout "${SOURCE_BRANCH}" >&2
git reset --hard "${TEMP_BRANCH}" -- >&2

# Clean up the temp branch.
git branch -D "${TEMP_BRANCH}" >&2

echo "Applied rebased state to '${SOURCE_BRANCH}' and deleted '${TEMP_BRANCH}'."
