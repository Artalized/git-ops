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
"""Which branches count as merged, and what the clean-up pipeline deletes of them."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import fixture_repository
import pytest
from fixture_repository import git
from test_branch_pipeline_nodes import node, run_node

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import branch_topology
import landed_work
import merged_branches

TASK = "task/clean-widget"
MILESTONE = "milestone/v2-auth"
RELEASE = "release/1.5"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A repository with one task that is ahead of its milestone without a conflict."""
    repository = fixture_repository.build(tmp_path / "workspace")
    fixture_repository.add_clean_task(repository, TASK)
    return repository


def output(workspace: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(workspace), *arguments], capture_output=True, text=True, check=True
    ).stdout.strip()


def squash(workspace: Path, name: str = TASK) -> None:
    git(workspace, "checkout", "--quiet", MILESTONE)
    git(workspace, "merge", "--quiet", "--squash", name)
    git(workspace, "commit", "--quiet", "--message", f"Integrate {name} (squashed)")


def merge_commit(workspace: Path, name: str, parent: str) -> None:
    git(workspace, "checkout", "--quiet", parent)
    git(workspace, "merge", "--quiet", "--no-ff", "--no-edit", name)


def configure(workspace: Path, **settings: object) -> None:
    directory = workspace / ".artalized"
    directory.mkdir()
    (directory / "branch-ops.json").write_text(json.dumps(settings))


def merge_milestone(workspace: Path, parent: str = "develop") -> None:
    merge_commit(workspace, MILESTONE, parent)
    git(workspace, "checkout", "--quiet", "--detach")


def commit_widget(workspace: Path, content: str) -> None:
    (workspace / "widget.txt").write_text(content)
    git(workspace, "add", "widget.txt")
    git(workspace, "commit", "--quiet", "--message", "Change the widget")


def is_landed(workspace: Path, name: str = TASK) -> bool:
    return landed_work.is_landed(branch_topology.GitSource(workspace), name, MILESTONE)


def clean_up(workspace: Path, *names: str) -> subprocess.CompletedProcess:
    script = node("delete-merged", "delete-merged.py")
    return run_node(script, workspace, {"branches": " ".join(names)})


def branches(workspace: Path) -> list[str]:
    return output(workspace, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()


def test_a_squash_lands_a_branch_and_an_update_keeps_it_landed(workspace):
    assert not is_landed(workspace)
    squash(workspace)
    assert is_landed(workspace)
    git(workspace, "checkout", "--quiet", TASK)
    git(workspace, "merge", "--quiet", "--no-edit", MILESTONE)
    assert is_landed(workspace)


def test_a_squash_stays_landed_after_the_parent_changed_the_same_lines(workspace):
    squash(workspace)
    commit_widget(workspace, "Something else\n")
    commit_widget(workspace, "Something else again\n")
    assert is_landed(workspace)


def test_a_reverted_squash_is_not_landed_also_after_new_changes(workspace):
    squash(workspace)
    git(workspace, "revert", "--no-edit", "HEAD")
    assert not is_landed(workspace)
    commit_widget(workspace, "Another widget\n")
    assert not is_landed(workspace)


def test_a_branch_that_went_on_after_its_squash_is_not_landed(workspace):
    squash(workspace)
    commit_widget(workspace, "Something else\n")
    git(workspace, "checkout", "--quiet", TASK)
    commit_widget(workspace, "More work\n")
    assert not is_landed(workspace)


def test_a_conflict_without_a_squash_is_not_landed(workspace):
    assert not is_landed(workspace, "task/login-form")


def test_a_binary_file_in_conflict_never_counts_as_landed(workspace):
    git(workspace, "checkout", "--quiet", "-b", "task/logo", MILESTONE)
    for branch, content in (("task/logo", b"\0one"), (MILESTONE, b"\0two")):
        git(workspace, "checkout", "--quiet", branch)
        (workspace / "logo.png").write_bytes(content)
        git(workspace, "add", "logo.png")
        git(workspace, "commit", "--quiet", "--message", "Add a logo")
    assert not is_landed(workspace, "task/logo")


def test_the_check_writes_nothing_to_the_repository(workspace):
    objects = workspace / ".git/objects"
    before = sorted(objects.rglob("*"))
    is_landed(workspace)
    assert sorted(objects.rglob("*")) == before


def test_a_clean_up_deletes_what_is_merged_and_says_how_to_undo_it(workspace):
    squash(workspace)
    commit = output(workspace, "rev-parse", TASK)

    completed = clean_up(workspace, TASK, "task/login-form", "task/unknown")

    assert completed.returncode == 0, completed.stderr
    assert TASK not in branches(workspace)
    assert "task/login-form" in branches(workspace)
    assert f"Kept task/login-form: {MILESTONE} does not have all of its work" in completed.stdout
    assert "Kept task/unknown: it does not exist" in completed.stdout
    deleted = next(line for line in completed.stdout.splitlines() if line.startswith("Deleted"))
    subprocess.run(deleted.split("back: ")[1], shell=True, cwd=workspace, check=True)
    assert output(workspace, "rev-parse", TASK) == commit


def test_a_clean_up_judges_the_branch_and_not_a_tag_with_its_name(workspace):
    git(workspace, "tag", TASK, MILESTONE)
    commit = output(workspace, "rev-parse", f"refs/heads/{TASK}")

    completed = clean_up(workspace, TASK)

    assert completed.returncode == 1
    assert f"{TASK}: {MILESTONE} does not have all of its work" in completed.stderr
    assert output(workspace, "rev-parse", f"refs/heads/{TASK}") == commit


def test_a_clean_up_deletes_a_landed_branch_that_shares_its_name_with_a_tag(workspace):
    squash(workspace)
    git(workspace, "tag", TASK, "develop")

    completed = clean_up(workspace, TASK)

    assert completed.returncode == 0, completed.stderr
    assert f"Deleted {TASK}" in completed.stdout
    assert f"refs/heads/{TASK}" not in output(workspace, "for-each-ref", "--format=%(refname)")
    assert output(workspace, "rev-parse", f"refs/tags/{TASK}") == output(
        workspace, "rev-parse", "refs/heads/develop"
    )


def test_a_clean_up_takes_the_name_git_gives_a_branch_beside_a_tag(workspace):
    squash(workspace)
    git(workspace, "tag", TASK, "develop")

    completed = clean_up(workspace, f"heads/{TASK}")

    assert completed.returncode == 0, completed.stderr
    assert f"Deleted {TASK}. To bring it back: git branch {TASK} " in completed.stdout
    assert f"refs/heads/{TASK}" not in output(workspace, "for-each-ref", "--format=%(refname)")


def test_a_clean_up_keeps_a_branch_open_in_a_worktree_under_either_name(workspace, tmp_path):
    squash(workspace)
    git(workspace, "tag", TASK, "develop")
    git(workspace, "worktree", "add", "--quiet", str(tmp_path / "open"), f"refs/heads/{TASK}")
    git(tmp_path / "open", "checkout", "--quiet", TASK)

    completed = clean_up(workspace, f"heads/{TASK}")

    assert completed.returncode == 1
    assert f"{TASK}: it is open in " in completed.stderr
    assert output(workspace, "rev-parse", f"refs/heads/{TASK}")


def test_a_clean_up_shows_each_outcome_on_the_run(workspace, tmp_path, monkeypatch):
    progress = tmp_path / "progress.txt"
    monkeypatch.setenv("ARTALIZED_HEADLINE_FILE", str(progress))
    squash(workspace)
    completed = clean_up(workspace, TASK, "task/unknown")
    assert progress.read_text() == completed.stdout
    assert len(completed.stdout.splitlines()) == 2


def test_a_clean_up_that_deletes_nothing_fails_with_the_reasons(workspace):
    completed = clean_up(workspace, TASK)
    assert completed.returncode == 1
    assert f"{TASK}: {MILESTONE} does not have all of its work" in completed.stderr
    assert TASK in branches(workspace)


@pytest.mark.parametrize("names", [("develop",), (MILESTONE,), ("master",), ()])
def test_a_clean_up_keeps_the_branches_that_others_build_on(workspace, names):
    git(workspace, "checkout", "--quiet", "--detach")
    before = branches(workspace)
    assert clean_up(workspace, *names).returncode == 1
    assert branches(workspace) == before


def test_a_clean_up_keeps_a_branch_that_is_open_in_a_clean_worktree(workspace):
    squash(workspace)
    git(workspace, "worktree", "add", "--quiet", str(workspace / ".worktrees/task"), TASK)
    completed = clean_up(workspace, TASK)
    assert "it is open in " in completed.stderr
    assert TASK in branches(workspace)


def test_a_clean_up_keeps_a_branch_in_the_middle_of_a_rebase(workspace):
    worktree = workspace / ".worktrees/task"
    git(workspace, "worktree", "add", "--quiet", str(worktree), TASK)
    subprocess.run(
        ["git", "rebase", "--exec", "false", MILESTONE], cwd=worktree, capture_output=True, check=False
    )
    squash(workspace)
    assert clean_up(workspace, TASK).returncode == 1
    assert TASK in branches(workspace)


def test_a_clean_up_keeps_long_lived_branches(workspace):
    squash(workspace)
    settings = workspace / ".artalized"
    settings.mkdir()
    (settings / "branch-ops.json").write_text(json.dumps({"longLived": [TASK]}))
    assert "it is long-lived" in clean_up(workspace, TASK).stderr
    shutil.rmtree(settings)
    reasons = merged_branches.reasons_to_keep(branch_topology.GitSource(workspace), {})
    assert reasons["requirements"] == "long-lived"


def test_a_clean_up_deletes_a_branch_that_was_merged_with_a_merge_commit(workspace):
    merge_commit(workspace, RELEASE, "master")
    commit = output(workspace, "rev-parse", RELEASE)

    completed = clean_up(workspace, RELEASE)

    assert completed.returncode == 0, completed.stderr
    assert RELEASE not in branches(workspace)
    undo = f"Deleted {RELEASE}, whose commits master has through a merge commit. To bring it back: "
    assert completed.stdout.startswith(undo)
    command = completed.stdout.strip().removeprefix(undo)
    subprocess.run(command, shell=True, cwd=workspace, check=True)
    assert output(workspace, "rev-parse", RELEASE) == commit


def test_a_clean_up_keeps_a_branch_that_went_on_after_its_merge_commit(workspace):
    merge_commit(workspace, RELEASE, "master")
    git(workspace, "checkout", "--quiet", "-b", "hotfix/crash", "master")
    fixture_repository.commit_file(workspace, "hotfix.txt", "Fix the crash")
    merge_commit(workspace, "hotfix/crash", "master")
    git(workspace, "checkout", "--quiet", RELEASE)
    fixture_repository.commit_file(workspace, "release.txt", "Cut 1.5 RC 2")
    git(workspace, "checkout", "--quiet", "master")

    completed = clean_up(workspace, RELEASE, "hotfix/crash")

    assert completed.returncode == 0, completed.stderr
    assert "hotfix/crash" not in branches(workspace)
    assert RELEASE in branches(workspace)
    assert f"Kept {RELEASE}: master does not have all of its work" in completed.stdout


def test_a_clean_up_tells_a_new_branch_from_one_merged_with_a_merge_commit(workspace):
    merge_commit(workspace, RELEASE, "master")
    git(workspace, "branch", "release/2.0", "master")
    git(workspace, "checkout", "--quiet", "-b", "hotfix/typo", "master")
    fixture_repository.commit_file(workspace, "hotfix.txt", "Fix the typo")
    git(workspace, "checkout", "--quiet", "master")
    git(workspace, "merge", "--quiet", "--ff-only", "hotfix/typo")

    completed = clean_up(workspace, RELEASE, "release/2.0", "hotfix/typo")

    assert completed.returncode == 0, completed.stderr
    deleted = f"Deleted {RELEASE}, whose commits master has through a merge commit."
    assert deleted in completed.stdout
    for name in ("release/2.0", "hotfix/typo"):
        reason = "master has no merge commit for it, so it is new or was fast-forwarded"
        assert name in branches(workspace)
        assert f"Kept {name}: {reason}" in completed.stdout


def test_a_clean_up_still_deletes_a_new_branch_of_a_squash_type(workspace):
    git(workspace, "branch", "task/empty", MILESTONE)
    completed = clean_up(workspace, "task/empty")
    assert completed.stdout.startswith("Deleted task/empty. To bring it back: ")
    assert "task/empty" not in branches(workspace)


def test_a_clean_up_keeps_a_merge_commit_branch_that_is_open_in_a_worktree(workspace):
    merge_commit(workspace, RELEASE, "master")
    git(workspace, "worktree", "add", "--quiet", str(workspace / ".worktrees/release"), RELEASE)
    completed = clean_up(workspace, RELEASE)
    assert "it is open in " in completed.stderr
    assert RELEASE in branches(workspace)


def test_a_clean_up_keeps_a_long_lived_branch_merged_with_a_merge_commit(workspace):
    merge_commit(workspace, RELEASE, "master")
    settings = workspace / ".artalized"
    settings.mkdir()
    (settings / "branch-ops.json").write_text(json.dumps({"longLived": [RELEASE]}))
    assert "it is long-lived" in clean_up(workspace, RELEASE).stderr
    assert RELEASE in branches(workspace)


def test_a_clean_up_keeps_a_merge_commit_branch_that_others_build_on(workspace):
    merge_commit(workspace, "develop", "master")
    git(workspace, "checkout", "--quiet", "--detach")
    completed = clean_up(workspace, "develop")
    assert completed.returncode == 1
    assert "develop: it is a branch that others land in by the rules" in completed.stderr
    assert "develop" in branches(workspace)


def test_the_trunk_and_a_type_without_a_strategy_are_never_merged(workspace):
    source = branch_topology.GitSource(workspace)
    merge_commit(workspace, RELEASE, "master")
    release = {"name": RELEASE, "strategy": "merge"}
    assert merged_branches.is_merged(source, release, "master")
    assert not merged_branches.is_merged(source, {**release, "strategy": None}, "master")
    missing = merged_branches.merge_state(source, release, "no-such-branch")
    assert missing == merged_branches.NOT_MERGED


def test_a_clean_up_keeps_a_merged_milestone_with_an_open_task(workspace):
    merge_milestone(workspace)
    completed = clean_up(workspace, MILESTONE)
    assert f"{MILESTONE}: {TASK}, task/login-form build on it" in completed.stderr
    assert MILESTONE in branches(workspace)


def test_a_clean_up_keeps_a_merged_hotfix_with_a_release_on_top(workspace):
    git(workspace, "checkout", "--quiet", "-b", "hotfix/crash", "master")
    fixture_repository.commit_file(workspace, "hotfix.txt", "Fix the crash")
    git(workspace, "checkout", "--quiet", "-b", "release/2.0")
    fixture_repository.commit_file(workspace, "release.txt", "Cut 2.0 RC")
    merge_commit(workspace, "hotfix/crash", "master")

    completed = clean_up(workspace, "hotfix/crash")

    assert "hotfix/crash: release/2.0 builds on it" in completed.stderr
    assert "hotfix/crash" in branches(workspace)


def test_a_task_created_after_the_merge_does_not_keep_the_milestone(workspace):
    git(workspace, "branch", "--quiet", "-D", TASK, "task/login-form")
    merge_milestone(workspace)
    git(workspace, "checkout", "--quiet", "-b", "task/later", "develop")
    fixture_repository.commit_file(workspace, "later.txt", "Start later work")

    completed = clean_up(workspace, MILESTONE)

    assert completed.returncode == 0, completed.stderr
    assert MILESTONE not in branches(workspace)


@pytest.mark.parametrize("changed_afterwards", [False, True])
def test_a_task_squashed_into_the_milestone_does_not_keep_it(workspace, changed_afterwards):
    git(workspace, "branch", "--quiet", "-D", "task/login-form")
    squash(workspace)
    if changed_afterwards:
        commit_widget(workspace, "Something else\n")
    merge_milestone(workspace)

    completed = clean_up(workspace, MILESTONE)

    assert completed.returncode == 0, completed.stderr
    assert MILESTONE not in branches(workspace)
    assert TASK in branches(workspace)


def test_a_clean_up_names_the_branches_whose_parent_a_merged_branch_still_is(workspace):
    configure(workspace, parents={MILESTONE: "master"})
    merge_milestone(workspace, "master")
    completed = clean_up(workspace, MILESTONE)
    assert f"{MILESTONE}: it is the parent of {TASK}, task/login-form" in completed.stderr
    assert MILESTONE in branches(workspace)


@pytest.mark.parametrize("settings", [{}, {"longLived": ["docs-site"]}])
def test_a_clean_up_keeps_a_merged_integration_branch_without_children(workspace, settings):
    git(workspace, "branch", "--quiet", "-D", TASK, "task/login-form", MILESTONE)
    merge_commit(workspace, "develop", "master")
    configure(workspace, **settings)

    completed = clean_up(workspace, "develop")

    assert "develop: it is a branch that others land in by the rules" in completed.stderr
    assert "develop" in branches(workspace)


def test_every_branch_that_the_rules_name_as_a_landing_target_stays(workspace):
    configuration = {
        "root": "trunk",
        "parents": {"task/x": "integration"},
        "types": [{"upstream": None}, {"upstream": "next"}, {"upstream": {"fallback": "spare"}}],
    }
    reasons = merged_branches.reasons_to_keep(branch_topology.GitSource(workspace), configuration)
    for name in ("trunk", "integration", "next", "spare"):
        assert reasons[name] == "a branch that others land in by the rules"


def test_a_reverted_merge_commit_still_counts_as_merged(workspace):
    merge_commit(workspace, RELEASE, "master")
    git(workspace, "revert", "--no-edit", "--mainline", "1", "HEAD")
    completed = clean_up(workspace, RELEASE)
    assert completed.returncode == 0, completed.stderr
    assert RELEASE not in branches(workspace)


def test_a_clean_up_says_when_a_branch_has_no_parent_here(workspace):
    configure(workspace, parents={RELEASE: "gone"})
    completed = clean_up(workspace, RELEASE)
    assert f"{RELEASE}: it has no parent branch here" in completed.stderr
    assert RELEASE in branches(workspace)


@pytest.mark.parametrize(
    "afterwards",
    ["develop goes on", "merged back", "task from develop", "milestone from its start"],
)
def test_a_clean_up_deletes_a_merged_release_that_was_cut_from_develop(workspace, afterwards):
    git(workspace, "checkout", "--quiet", "develop")
    fixture_repository.commit_file(workspace, "develop.txt", "Ready for 2.0")
    if afterwards == "milestone from its start":
        git(workspace, "checkout", "--quiet", "-b", "milestone/other")
        fixture_repository.commit_file(workspace, "other.txt", "Start the other milestone")
    git(workspace, "checkout", "--quiet", "-b", "release/2.0", "develop")
    fixture_repository.commit_file(workspace, "release.txt", "Cut 2.0 RC")
    merge_commit(workspace, "release/2.0", "master")
    if afterwards in ("merged back", "task from develop"):
        merge_commit(workspace, "release/2.0", "develop")
    if afterwards == "task from develop":
        git(workspace, "checkout", "--quiet", "-b", "task/later")
        fixture_repository.commit_file(workspace, "later.txt", "Start later work")
    git(workspace, "checkout", "--quiet", "develop")
    fixture_repository.commit_file(workspace, "develop.txt", "Work after the release")
    git(workspace, "checkout", "--quiet", "--detach")

    completed = clean_up(workspace, "release/2.0")

    assert completed.returncode == 0, completed.stderr
    assert "release/2.0" not in branches(workspace)


def test_a_clean_up_keeps_a_merged_milestone_that_a_task_took_in_by_a_merge(workspace):
    git(workspace, "branch", "milestone/m", "develop")
    git(workspace, "checkout", "--quiet", "-b", "task/a", "develop")
    fixture_repository.commit_file(workspace, "task.txt", "Start the task")
    git(workspace, "checkout", "--quiet", "milestone/m")
    fixture_repository.commit_file(workspace, "milestone-m.txt", "Start the milestone")
    merge_commit(workspace, "milestone/m", "task/a")
    merge_commit(workspace, "milestone/m", "develop")
    git(workspace, "checkout", "--quiet", "--detach")

    completed = clean_up(workspace, "milestone/m")

    assert "milestone/m: task/a builds on it" in completed.stderr
    assert "milestone/m" in branches(workspace)


def test_a_branch_that_git_cannot_judge_is_kept_and_the_others_are_still_judged(workspace):
    squash(workspace)
    merge_commit(workspace, RELEASE, "master")
    (workspace / ".git/refs/heads/broken").write_text("1" * 40 + "\n")

    completed = clean_up(workspace, RELEASE, TASK)

    assert completed.returncode == 0, completed.stderr
    assert f"Kept {RELEASE}: git could not judge it: " in completed.stdout
    assert f"Deleted {TASK}." in completed.stdout
    assert (workspace / ".git/refs/heads" / RELEASE).exists()


@pytest.mark.parametrize("goes_on", [True, False])
def test_a_task_merged_into_its_milestone_keeps_it_only_when_it_went_on(workspace, goes_on):
    git(workspace, "checkout", "--quiet", "-b", "milestone/m", "develop")
    fixture_repository.commit_file(workspace, "milestone-m.txt", "Start the milestone")
    git(workspace, "checkout", "--quiet", "-b", "task/a")
    fixture_repository.commit_file(workspace, "task.txt", "Start the task")
    merge_commit(workspace, "task/a", "milestone/m")
    if goes_on:
        git(workspace, "checkout", "--quiet", "task/a")
        fixture_repository.commit_file(workspace, "task.txt", "Go on with the task")
    merge_commit(workspace, "milestone/m", "develop")
    git(workspace, "checkout", "--quiet", "--detach")

    completed = clean_up(workspace, "milestone/m")

    assert ("milestone/m" in branches(workspace)) == goes_on
    assert ("milestone/m: task/a builds on it" in completed.stderr) == goes_on


def test_a_clean_up_keeps_a_milestone_that_a_later_one_was_merged_back_into(workspace):
    git(workspace, "checkout", "--quiet", "-b", "milestone/m", "develop")
    fixture_repository.commit_file(workspace, "milestone-m.txt", "Start the milestone")
    git(workspace, "checkout", "--quiet", "-b", "milestone/n")
    fixture_repository.commit_file(workspace, "milestone-n.txt", "Start the next milestone")
    merge_commit(workspace, "milestone/n", "milestone/m")
    git(workspace, "checkout", "--quiet", "milestone/n")
    fixture_repository.commit_file(workspace, "milestone-n.txt", "Go on with the next milestone")
    merge_commit(workspace, "milestone/m", "develop")
    git(workspace, "checkout", "--quiet", "--detach")

    completed = clean_up(workspace, "milestone/m")

    assert "milestone/m: milestone/n builds on it" in completed.stderr
    assert "milestone/m" in branches(workspace)
