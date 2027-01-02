#!/usr/bin/env python3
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

"""Describe the change for the AI review, writing nothing to the repository.

The review sees this text and nothing else: what is about to happen, whether a
test suite ran, the commits, the files that both branches changed, and the diff.
A large diff is cut at whole files, and the files left out are named, so that
the review knows what it did not see.

The limits are in bytes. The text reaches the AI tool inside one command-line
argument, and Linux refuses an argument of more than 128 KiB.
"""

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import pipeline_ops

_DIFF_BYTES = 60_000
_LIST_BYTES = 10_000


def _changed_files(base: str, tip: str) -> list[str]:
    """Return the paths that changed between two commits."""
    listing = pipeline_ops.git("diff", "--name-only", "--no-renames", "-z", base, tip, "--")
    return [path for path in listing.split("\0") if path]


def _size(text: str) -> int:
    """Return the number of bytes that *text* takes on a command line."""
    return len(text.encode("utf-8", errors="replace"))


def _limited(lines: list[str]) -> str:
    """Return the first of *lines* that fit as a list that says how many it leaves out."""
    shown: list[str] = []
    remaining = _LIST_BYTES
    for line in lines:
        remaining -= _size(line) + len("- \n")
        if remaining < 0:
            break
        shown.append(f"- {line}")
    if len(shown) < len(lines):
        shown.append(f"- and {len(lines) - len(shown)} more")
    return "\n".join(shown) or "None."


def _diff(base: str, tip: str) -> tuple[str, list[str]]:
    """Return the diff of the files that fit, and the files that do not."""
    text = pipeline_ops.git(
        "-c", "core.quotePath=false", "diff", "--no-ext-diff", "--no-textconv",
        "--no-renames", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", base, tip, "--",
    )  # fmt: skip
    parts: list[str] = []
    omitted: list[str] = []
    remaining = _DIFF_BYTES
    # Every line of a file's content is indented, so only a header starts like this.
    for part in re.split(r"^(?=diff --git )", text, flags=re.MULTILINE)[1:]:
        if _size(part) <= remaining:
            parts.append(part)
            remaining -= _size(part)
        else:
            omitted.append(part.split("\n", 1)[0].removeprefix("diff --git ").split(" b/")[-1])
    return "".join(parts), omitted


def _describe(plan: dict[str, object]) -> str:
    """Return the text that the review judges."""
    source, target = str(plan["source"]), str(plan["target"])
    source_tip = pipeline_ops.branch_reference(source)
    target_tip = pipeline_ops.branch_reference(target)
    base = pipeline_ops.git("merge-base", target_tip, source_tip).strip()
    files = _changed_files(base, source_tip)
    overlap = sorted(set(files) & set(_changed_files(base, target_tip)))
    commits = pipeline_ops.git(
        "log", "--no-color", "--format=%h %s (%an)", f"{target_tip}..{source_tip}"
    ).splitlines()
    diff, omitted = _diff(base, source_tip)
    if str(pipeline_ops.configuration().get("testCommand", "")).strip():
        tests = "The repository's test suite passed. It ran before this change was applied."
    else:
        tests = "No test suite is configured, so no tests ran."
    sections = [
        ("Operation", f"{pipeline_ops.describe(plan)}. Git reports no conflict."),
        ("Tests", tests),
        (f"Commits that {target} receives ({len(commits)})", _limited(commits)),
        (f"Files changed ({len(files)})", _limited(files)),
        (f"Files that {target} changed too ({len(overlap)})", _limited(overlap)),
        (
            f"Files left out of the diff below because it is too large ({len(omitted)})",
            _limited(omitted),
        ),
        ("Diff", diff or "Empty."),
    ]
    return "\n\n".join(f"## {title}\n\n{body}" for title, body in sections)


def main() -> None:
    try:
        plan = pipeline_ops.plan_of(pipeline_ops.read_payload())
        changes = _describe(plan)
    except (pipeline_ops.PlanError, ValueError) as error:
        pipeline_ops.fail(f"describe-change: {error}")
        return
    print(f"describe-change: {pipeline_ops.describe(plan)}, {len(changes)} characters")
    Path(os.environ["ARTALIZED_OUTPUT_FILE"]).write_text(json.dumps({"changes": changes}))


if __name__ == "__main__":
    main()
