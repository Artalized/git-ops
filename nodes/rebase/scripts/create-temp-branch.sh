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

SOURCE_BRANCH=$(git branch --show-current)
if [ -z "${SOURCE_BRANCH}" ]; then
    echo "ERROR: not on a named branch (detached HEAD)." >&2
    exit 1
fi

TEMP_BRANCH="${SOURCE_BRANCH}-rebase"

# Refuse to proceed if the temp branch already exists.
if git show-ref --verify --quiet "refs/heads/${TEMP_BRANCH}"; then
    echo "ERROR: branch '${TEMP_BRANCH}' already exists. Delete it first:" >&2
    echo "  git branch -D ${TEMP_BRANCH}" >&2
    exit 1
fi

git checkout -b "${TEMP_BRANCH}" >&2
echo "Created temp branch '${TEMP_BRANCH}' from '${SOURCE_BRANCH}'."
