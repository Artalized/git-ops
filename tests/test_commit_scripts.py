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
"""Focused per-script tests for the commit node scripts.

Each test invokes the deterministic script nodes directly with crafted inputs on
an isolated throwaway git repository, covering the acceptance criteria that a
happy-path engine run alone would not exercise:

- check-preconditions: rebase/mainline-guard/staging-strategy detection and the
  clean no-op when there is nothing to commit (AC-003, AC-004); the optional
  trigger-time target-branch switch and its interaction with the mainline
  guard and an in-progress rebase (arch-001).
- stage: applies the staging strategy and emits the agent context (AC-002).
- execute-plan: produces atomic commits from a plan and retries once past a
  pre-commit hook that re-formats files (AC-006).
- validate-commits: enforces the conventional-commit format and fails on a
  violation (AC-006).
- push: skips on a detached HEAD and when no remote is configured (AC-007).
- summarize / noop-end: emit a structured human-readable result (AC-007).
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

_SCRIPTS_DIR = Path(__file__).parent.parent / "nodes" / "commit" / "scripts"


def _run(cmd, cwd, input_text=None, env=None, check=True):
    result = subprocess.run(
        cmd,
        cwd=str(cwd),
        input=input_text,
        capture_output=True,
        text=True,
        env=env or os.environ.copy(),
        check=False,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"Command {cmd!r} failed (rc={result.returncode}):\n"
            f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
        )
    return result


def _git(args, cwd, check=True):
    return _run(["git"] + args, cwd=cwd, check=check)


def _script(name: str) -> str:
    return str(_SCRIPTS_DIR / name)


@pytest.fixture()
def repo(tmp_path):
    """A fresh git repository with one initial commit on branch 'work'."""
    local = tmp_path / "repo"
    local.mkdir()
    _git(["init", "-b", "work"], cwd=local)
    _git(["config", "user.email", "test@example.com"], cwd=local)
    _git(["config", "user.name", "Test"], cwd=local)
    (local / "seed.txt").write_text("seed\n")
    _git(["add", "seed.txt"], cwd=local)
    _git(["commit", "-m", "chore: seed"], cwd=local)
    return local


def _state_path(repo: Path) -> Path:
    return repo / ".git" / "commit.state"


def _last_stdout_line(result) -> str:
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    return lines[-1] if lines else ""


# --- check-preconditions --------------------------------------------------


def test_check_preconditions_no_changes_is_noop(repo):
    """A clean tree routes to the `no-changes` no-op channel."""
    result = _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    assert _last_stdout_line(result) == "no-changes"


def test_check_preconditions_stage_all_when_nothing_staged(repo):
    """An unstaged modification selects the stage-all strategy and has-changes."""
    (repo / "new.txt").write_text("hello\n")
    result = _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    assert _last_stdout_line(result) == "has-changes"
    state = _state_path(repo).read_text()
    assert "STAGING_STRATEGY=stage-all" in state


def test_check_preconditions_pre_staged_strategy(repo):
    """Pre-staged files select the pre-staged strategy."""
    (repo / "a.txt").write_text("a\n")
    (repo / "b.txt").write_text("b\n")
    _git(["add", "a.txt"], cwd=repo)
    result = _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    assert _last_stdout_line(result) == "has-changes"
    state = _state_path(repo).read_text()
    assert "STAGING_STRATEGY=pre-staged" in state


def test_check_preconditions_message_wording_threaded(repo):
    """The optional trigger-time wording is persisted for the agent node.

    The wording is stored %q-quoted (spaces escaped) so the state file stays a
    re-sourceable KEY=value document; assert it round-trips back to the original
    value when the state file is sourced by a downstream node."""
    (repo / "new.txt").write_text("hello\n")
    wording = "configure custom password for secrets"
    payload = json.dumps({"message": wording})
    _run([_script("check-preconditions.sh")], cwd=repo, input_text=payload)
    sourced = _run(
        ["bash", "-c", f'source "{_state_path(repo)}"; printf "%s" "$USER_MESSAGE"'],
        cwd=repo,
    ).stdout
    assert sourced == wording


def test_mainline_guard_detach_fallback(repo):
    """On the protected mainline the detach fallback detaches HEAD, off mainline."""
    _git(["branch", "-m", "work", "master"], cwd=repo)
    artalized = repo / ".artalized"
    artalized.mkdir()
    (artalized / "config.json").write_text(json.dumps({"mainline_branch": "master"}))
    (repo / "new.txt").write_text("hello\n")
    result = _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    assert _last_stdout_line(result) == "has-changes"
    # HEAD is now detached: no current branch name.
    branch = _git(["branch", "--show-current"], cwd=repo).stdout.strip()
    assert branch == ""
    assert "GUARD_ACTION=detach" in _state_path(repo).read_text()


def test_mainline_guard_create_branch_fallback(repo):
    """The create-branch fallback moves off mainline onto a fresh work branch."""
    _git(["branch", "-m", "work", "master"], cwd=repo)
    artalized = repo / ".artalized"
    artalized.mkdir()
    (artalized / "config.json").write_text(
        json.dumps(
            {"mainline_branch": "master", "mainline_commit_guard_fallback": "create-branch"}
        )
    )
    (repo / "new.txt").write_text("hello\n")
    _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    branch = _git(["branch", "--show-current"], cwd=repo).stdout.strip()
    assert branch != "" and branch != "master"
    assert "GUARD_ACTION=create-branch" in _state_path(repo).read_text()


@pytest.mark.parametrize("name", ["main", "master"])
def test_the_main_branch_is_guarded_without_any_configuration(repo, name):
    _git(["branch", "-m", "work", name], cwd=repo)
    (repo / "new.txt").write_text("hello\n")
    _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    assert _git(["branch", "--show-current"], cwd=repo).stdout.strip() == ""
    assert "GUARD_ACTION=detach" in _state_path(repo).read_text()


@pytest.mark.parametrize("name", ["main", "master"])
def test_the_first_commits_of_a_repository_land_on_its_main_branch(tmp_path, name):
    origin = tmp_path / "origin.git"
    _git(["init", "--bare", "-b", name, str(origin)], cwd=tmp_path)
    repo = tmp_path / "new"
    repo.mkdir()
    _git(["init", "-b", name], cwd=repo)
    _git(["config", "user.email", "test@example.com"], cwd=repo)
    _git(["config", "user.name", "Test"], cwd=repo)
    _git(["remote", "add", "origin", str(origin)], cwd=repo)
    (repo / "a.txt").write_text("a\n")
    (repo / "b.txt").write_text("b\n")
    _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    _run([_script("stage.sh")], cwd=repo, input_text="has-changes")
    plan = [
        {"message": "feat(a): add a", "files": ["a.txt"]},
        {"message": "feat(b): add b", "files": ["b.txt"]},
    ]
    result = _run([_script("execute-plan.sh")], cwd=repo, input_text=json.dumps(plan))
    _run([_script("validate-commits.sh")], cwd=repo, input_text=result.stdout)
    _run([_script("push.sh")], cwd=repo, input_text="{}")
    _run([_script("summarize.sh")], cwd=repo, input_text="{}")
    assert _git(["log", "--format=%s", name], cwd=origin).stdout.split("\n")[:2] == [
        "feat(b): add b",
        "feat(a): add a",
    ]
    assert _git(["status", "--porcelain"], cwd=repo).stdout == ""


def test_the_only_branch_of_a_repository_is_not_taken_for_the_main_one(repo):
    (repo / "new.txt").write_text("hello\n")
    _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    assert _git(["branch", "--show-current"], cwd=repo).stdout.strip() == "work"


def test_a_repository_can_allow_commits_on_its_main_branch(repo):
    _git(["branch", "-m", "work", "main"], cwd=repo)
    (repo / ".artalized").mkdir()
    (repo / ".artalized" / "config.json").write_text(
        json.dumps({"mainline_commit_guard_fallback": "allow"})
    )
    (repo / "new.txt").write_text("hello\n")
    _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    assert _git(["branch", "--show-current"], cwd=repo).stdout.strip() == "main"


def test_check_preconditions_switches_to_target_branch(repo):
    """arch-001: an explicit target_branch input switches the checkout before
    staging, so a UI-triggered run can commit onto a branch other than
    whatever happens to be checked out."""
    _git(["branch", "feature"], cwd=repo)
    (repo / "new.txt").write_text("hello\n")
    payload = json.dumps({"target_branch": "feature"})
    result = _run([_script("check-preconditions.sh")], cwd=repo, input_text=payload)
    assert _last_stdout_line(result) == "has-changes"
    branch = _git(["branch", "--show-current"], cwd=repo).stdout.strip()
    assert branch == "feature"
    assert "CURRENT_BRANCH=feature" in _state_path(repo).read_text()


def test_check_preconditions_target_branch_missing_fails(repo):
    """A target_branch that does not exist locally or on origin fails the
    precondition step with a clear error rather than a raw git error."""
    (repo / "new.txt").write_text("hello\n")
    payload = json.dumps({"target_branch": "does-not-exist"})
    result = _run(
        [_script("check-preconditions.sh")], cwd=repo, input_text=payload, check=False
    )
    assert result.returncode != 0
    assert "does-not-exist" in result.stderr


def test_check_preconditions_target_branch_still_mainline_guarded(repo):
    """Requesting the protected mainline branch as target_branch does not
    bypass the mainline guard — the run is still routed off mainline."""
    _git(["branch", "-m", "work", "master"], cwd=repo)
    _git(["checkout", "-b", "other"], cwd=repo)
    artalized = repo / ".artalized"
    artalized.mkdir()
    (artalized / "config.json").write_text(json.dumps({"mainline_branch": "master"}))
    (repo / "new.txt").write_text("hello\n")
    payload = json.dumps({"target_branch": "master"})
    result = _run([_script("check-preconditions.sh")], cwd=repo, input_text=payload)
    assert _last_stdout_line(result) == "has-changes"
    branch = _git(["branch", "--show-current"], cwd=repo).stdout.strip()
    assert branch == ""
    assert "GUARD_ACTION=detach" in _state_path(repo).read_text()


def test_check_preconditions_target_branch_during_rebase_fails(repo):
    """Switching branches mid-rebase is refused with a clear error instead of
    a confusing raw git failure."""
    git_dir = repo / ".git" / "rebase-merge"
    git_dir.mkdir()
    _git(["branch", "feature"], cwd=repo)
    payload = json.dumps({"target_branch": "feature"})
    result = _run(
        [_script("check-preconditions.sh")], cwd=repo, input_text=payload, check=False
    )
    assert result.returncode != 0
    assert "rebase is in progress" in result.stderr


# --- stage ----------------------------------------------------------------


def test_stage_emits_agent_context(repo):
    """stage applies the strategy and emits files + diff JSON for the agent."""
    (repo / "x.py").write_text("print('x')\n")
    (repo / "y.py").write_text("print('y')\n")
    _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    result = _run([_script("stage.sh")], cwd=repo, input_text="has-changes")
    payload = json.loads(_last_stdout_line(result))
    assert set(payload["files"]) == {"x.py", "y.py"}
    assert "diff" in payload and payload["diff"]
    # stage unstages again so execute-plan owns per-group staging.
    staged = _git(["diff", "--cached", "--name-only"], cwd=repo).stdout.strip()
    assert staged == ""


# --- execute-plan ---------------------------------------------------------


def _prime_for_plan(repo: Path, files: dict[str, str]):
    for name, content in files.items():
        (repo / name).write_text(content)
    _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    _run([_script("stage.sh")], cwd=repo, input_text="has-changes")


def test_execute_plan_creates_atomic_commits(repo):
    """execute-plan produces exactly one commit per group, each atomic."""
    _prime_for_plan(repo, {"auth.py": "a\n", "db.py": "d\n"})
    plan = json.dumps(
        {
            "groups": [
                {"message": "feat(auth): add auth module", "files": ["auth.py"]},
                {"message": "feat(db): add db module", "files": ["db.py"]},
            ]
        }
    )
    result = _run([_script("execute-plan.sh")], cwd=repo, input_text=plan)
    assert json.loads(_last_stdout_line(result))["commits_created"] == 2
    subjects = _git(["log", "-2", "--pretty=%s"], cwd=repo).stdout.split("\n")
    assert "feat(db): add db module" in subjects
    assert "feat(auth): add auth module" in subjects
    # Working tree is clean afterwards.
    assert _git(["status", "--porcelain"], cwd=repo).stdout.strip() == ""


def _commit_all(repo: Path, check: bool = True):
    """Run the scripts up to the commit, with one group that holds every listed file."""
    _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    staged = json.loads(
        _last_stdout_line(_run([_script("stage.sh")], cwd=repo, input_text="has-changes"))
    )
    plan = json.dumps([{"message": "feat(x): change x", "files": staged["files"]}])
    return _run([_script("execute-plan.sh")], cwd=repo, input_text=plan, check=check)


def _stage_first_line_only(repo: Path) -> None:
    (repo / "seed.txt").write_text("seed\nstaged\n")
    _git(["add", "seed.txt"], cwd=repo)
    (repo / "seed.txt").write_text("seed\nstaged\nleft out\n")


def test_only_the_staged_part_of_a_file_is_committed(repo):
    _stage_first_line_only(repo)
    _commit_all(repo)
    assert _git(["show", "HEAD:seed.txt"], cwd=repo).stdout == "seed\nstaged\n"
    assert (repo / "seed.txt").read_text() == "seed\nstaged\nleft out\n"


def test_a_retry_after_a_hook_leaves_the_unstaged_part_out(repo):
    _install_hook(
        repo,
        "pre-commit",
        'marker="$(git rev-parse --git-dir)/hook-ran"\n'
        'if [ ! -f "$marker" ]; then touch "$marker"; exit 1; fi\n',
    )
    _stage_first_line_only(repo)
    _commit_all(repo)
    assert _git(["show", "HEAD:seed.txt"], cwd=repo).stdout == "seed\nstaged\n"


def test_a_refused_commit_keeps_what_was_staged(repo):
    _install_hook(repo, "pre-commit", "exit 1\n")
    _stage_first_line_only(repo)
    assert _commit_all(repo, check=False).returncode != 0
    assert _git(["show", ":seed.txt"], cwd=repo).stdout == "seed\nstaged\n"


def test_a_file_outside_the_selection_is_refused(repo):
    (repo / "in.txt").write_text("in\n")
    (repo / "out.txt").write_text("out\n")
    _git(["add", "in.txt"], cwd=repo)
    _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    _run([_script("stage.sh")], cwd=repo, input_text="has-changes")
    plan = json.dumps([{"message": "feat(x): add x", "files": ["in.txt", "out.txt"]}])
    result = _run([_script("execute-plan.sh")], cwd=repo, input_text=plan, check=False)
    assert result.returncode != 0
    assert "'out.txt'" in result.stderr
    assert _git(["diff", "--cached", "--name-only"], cwd=repo).stdout == "in.txt\n"


@pytest.mark.parametrize("staged", [True, False])
def test_a_renamed_file_leaves_no_copy_behind(repo, staged):
    if staged:
        _git(["mv", "seed.txt", "renamed.txt"], cwd=repo)
    else:
        (repo / "seed.txt").rename(repo / "renamed.txt")
    _commit_all(repo)
    assert _git(["ls-files"], cwd=repo).stdout == "renamed.txt\n"
    assert _git(["status", "--porcelain"], cwd=repo).stdout == ""


def test_names_with_unusual_characters_are_committed(repo):
    for name in ("caf\u00e9.txt", "[id].tsx", "two words.txt"):
        (repo / name).write_text("x\n")
    _commit_all(repo)
    assert _git(["status", "--porcelain"], cwd=repo).stdout == ""


def test_execute_plan_retries_past_precommit_hook(repo):
    """A pre-commit hook that reformats the file is retried once and succeeds."""
    hook_dir = repo / ".git" / "hooks"
    hook = hook_dir / "pre-commit"
    # First invocation reformats the staged file and fails; the marker makes the
    # second invocation a no-op that passes.
    hook.write_text(
        "#!/usr/bin/env bash\n"
        'marker="$(git rev-parse --git-dir)/hook-ran"\n'
        'if [ ! -f "$marker" ]; then\n'
        '  touch "$marker"\n'
        '  echo "formatted" >> fmt.py\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n"
    )
    hook.chmod(0o755)
    _prime_for_plan(repo, {"fmt.py": "x\n"})
    plan = json.dumps({"groups": [{"message": "feat(fmt): add fmt", "files": ["fmt.py"]}]})
    result = _run([_script("execute-plan.sh")], cwd=repo, input_text=plan)
    assert json.loads(_last_stdout_line(result))["commits_created"] == 1
    # The formatter's change made it into the commit.
    committed = _git(["show", "HEAD:fmt.py"], cwd=repo).stdout
    assert "formatted" in committed


def _install_hook(repo: Path, name: str, body: str) -> None:
    hook = repo / ".git" / "hooks" / name
    hook.write_text("#!/usr/bin/env bash\n" + body)
    hook.chmod(0o755)


def _run_single_group_plan(repo: Path, files: dict[str, str]):
    _prime_for_plan(repo, files)
    plan = json.dumps({"groups": [{"message": "feat(x): add x", "files": list(files)}]})
    return _run([_script("execute-plan.sh")], cwd=repo, input_text=plan, check=False)


def test_execute_plan_names_plain_pre_commit_hook_and_exit_code(repo):
    """A plain pre-commit hook that refuses is named with its exit code."""
    _install_hook(repo, "pre-commit", "exit 3\n")
    result = _run_single_group_plan(repo, {"x.py": "x\n"})
    assert result.returncode != 0
    assert (
        "ERROR: commit for group 0 ('feat(x): add x') refused by hook 'pre-commit' (exit code 3)."
        in result.stderr
    )


def test_execute_plan_names_commit_msg_hook_when_pre_commit_passes(repo):
    """With a passing pre-commit, the refusing commit-msg hook is named."""
    _install_hook(repo, "pre-commit", "exit 0\n")
    _install_hook(repo, "commit-msg", "exit 5\n")
    result = _run_single_group_plan(repo, {"x.py": "x\n"})
    assert result.returncode != 0
    assert "refused by hook 'commit-msg' (exit code 5)" in result.stderr


def test_execute_plan_names_pre_commit_framework_hook(repo):
    """pre-commit framework output names the failing hook id and exit code."""
    _install_hook(
        repo,
        "pre-commit",
        "echo 'ruff.....Failed'\necho '- hook id: ruff'\necho '- exit code: 1'\nexit 1\n",
    )
    result = _run_single_group_plan(repo, {"x.py": "x\n"})
    assert result.returncode != 0
    assert "refused by hook 'ruff' (exit code 1)" in result.stderr


def test_execute_plan_reports_generic_failure_without_a_hook(repo):
    """A commit failing with no hook installed never invents a hook name."""
    _run(["git", "config", "user.useConfigOnly", "true"], cwd=repo)
    _run(["git", "config", "--unset", "user.email"], cwd=repo)
    env = os.environ.copy()
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    _prime_for_plan(repo, {"x.py": "x\n"})
    plan = json.dumps({"groups": [{"message": "feat(x): add x", "files": ["x.py"]}]})
    result = _run([_script("execute-plan.sh")], cwd=repo, input_text=plan, env=env, check=False)
    assert result.returncode != 0
    assert "refused by hook" not in result.stderr
    assert "'git commit' failed for group 0" in result.stderr


def test_execute_plan_retry_success_emits_no_diagnostic(repo):
    """A hook that passes on the retry leaves no refusal diagnostic."""
    _install_hook(
        repo,
        "pre-commit",
        'marker="$(git rev-parse --git-dir)/hook-ran"\n'
        'if [ ! -f "$marker" ]; then touch "$marker"; exit 1; fi\n'
        "exit 0\n",
    )
    result = _run_single_group_plan(repo, {"x.py": "x\n"})
    assert result.returncode == 0
    assert "refused by hook" not in result.stderr


# --- validate-commits -----------------------------------------------------


def test_validate_commits_accepts_conventional(repo):
    _prime_for_plan(repo, {"ok.py": "o\n"})
    plan = json.dumps({"groups": [{"message": "feat(ok): add ok", "files": ["ok.py"]}]})
    _run([_script("execute-plan.sh")], cwd=repo, input_text=plan)
    result = _run([_script("validate-commits.sh")], cwd=repo, input_text="{}")
    assert result.returncode == 0


def test_validate_commits_rejects_non_conventional(repo):
    """A non-conforming message recorded by execute-plan fails validation."""
    # Prime state + a commit, then poison the recorded commit list in the state
    # file so validate-commits sees a non-conforming subject. execute-plan
    # records the list base64-encoded on the CREATED_COMMITS_B64 line, so the
    # poisoned list is re-encoded the same way.
    import base64
    import re

    _prime_for_plan(repo, {"bad.py": "b\n"})
    plan = json.dumps({"groups": [{"message": "feat(bad): add bad", "files": ["bad.py"]}]})
    _run([_script("execute-plan.sh")], cwd=repo, input_text=plan)
    state_path = _state_path(repo)
    sha = _git(["rev-parse", "--short", "HEAD"], cwd=repo).stdout.strip()
    poisoned_list = f"{sha}\tthis is not conventional\n"
    poisoned_b64 = base64.b64encode(poisoned_list.encode()).decode()
    content = state_path.read_text()
    content = re.sub(
        r"^CREATED_COMMITS_B64=.*$",
        f"CREATED_COMMITS_B64={poisoned_b64}",
        content,
        flags=re.MULTILINE,
    )
    state_path.write_text(content)
    result = _run([_script("validate-commits.sh")], cwd=repo, input_text="{}", check=False)
    assert result.returncode != 0
    assert "Conventional Commits" in result.stderr


# --- push -----------------------------------------------------------------


def _validate(repo, env=None):
    """Run validate-commits.sh and return its outputs."""
    output_file = repo.parent / "outputs.json"
    _run(
        [_script("validate-commits.sh")],
        cwd=repo,
        input_text="{}",
        env={**os.environ, **(env or {}), "ARTALIZED_OUTPUT_FILE": str(output_file)},
    )
    return json.loads(output_file.read_text())


def _commit_one_file(repo):
    _prime_for_plan(repo, {"p.py": "p\n"})
    plan = json.dumps({"groups": [{"message": "feat(p): add p", "files": ["p.py"]}]})
    _run([_script("execute-plan.sh")], cwd=repo, input_text=plan)


def test_nothing_is_pushed_without_a_remote(repo):
    _commit_one_file(repo)
    assert _validate(repo) == {"can_push": False, "branch": "work"}
    assert "PUSH_DISPOSITION=skipped-no-remote" in _state_path(repo).read_text()


def test_nothing_is_pushed_from_a_detached_head(repo):
    _commit_one_file(repo)
    _git(["checkout", "--detach"], cwd=repo)
    assert _validate(repo) == {"can_push": False, "branch": ""}
    assert "PUSH_DISPOSITION=skipped-detached-head" in _state_path(repo).read_text()


def test_a_branch_that_changed_during_the_run_is_not_pushed(repo):
    _commit_one_file(repo)
    _git(["checkout", "-B", "main"], cwd=repo)
    result = _run([_script("validate-commits.sh")], cwd=repo, input_text="{}", check=False)
    assert result.returncode != 0
    assert "is now on 'main'" in result.stderr


@pytest.mark.parametrize("sandboxed", [True, False])
def test_an_https_origin_is_pushed_only_outside_the_sandbox(repo, sandboxed):
    """In the sandbox the engine rewrites the origin to its own helper."""
    url = "https://example.invalid/shop.git"
    _git(["remote", "add", "origin", url], cwd=repo)
    _commit_one_file(repo)
    rewrite = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.artalized::origin.insteadOf",
        "GIT_CONFIG_VALUE_0": url,
    }
    assert _validate(repo, rewrite if sandboxed else {}) == {
        "can_push": not sandboxed,
        "branch": "work",
    }


def test_a_run_can_start_on_no_branch(repo):
    """The command line names a detached checkout `HEAD`, which is not a branch."""
    _git(["checkout", "--detach"], cwd=repo)
    (repo / "new.txt").write_text("hello\n")
    _run(
        [_script("check-preconditions.sh")],
        cwd=repo,
        input_text=json.dumps({"target_branch": "HEAD"}),
    )
    assert "CURRENT_BRANCH=''" in _state_path(repo).read_text()


# --- summarize / noop-end -------------------------------------------------


def test_summarize_emits_structured_result(repo):
    _prime_for_plan(repo, {"s.py": "s\n"})
    plan = json.dumps({"groups": [{"message": "feat(s): add s", "files": ["s.py"]}]})
    _run([_script("execute-plan.sh")], cwd=repo, input_text=plan)
    _validate(repo)
    result = _run([_script("summarize.sh")], cwd=repo, input_text="{}")
    assert "commit: commits created" in result.stdout
    assert "feat(s): add s" in result.stdout
    # The terminal node consumes the state file.
    assert not _state_path(repo).exists()


def test_summarize_says_how_to_keep_commits_made_off_the_main_branch(repo):
    _git(["branch", "-m", "work", "main"], cwd=repo)
    (repo / "new.txt").write_text("hello\n")
    _commit_all(repo)
    _validate(repo)
    result = _run([_script("summarize.sh")], cwd=repo, input_text="{}")
    assert "You were on main" in result.stdout
    assert "git switch -c" in result.stdout


def test_noop_end_emits_clean_result(repo):
    _run([_script("check-preconditions.sh")], cwd=repo, input_text="{}")
    result = _run([_script("noop-end.sh")], cwd=repo, input_text="{}")
    assert "no changes to commit" in result.stdout.lower()
    assert not _state_path(repo).exists()


def test_a_branch_name_is_never_run_as_a_command(repo):
    """The state file is sourced by later nodes, so a branch name must stay text."""
    _git(["checkout", "-b", "topic/$(touch${IFS}owned)"], cwd=repo)
    _prime_for_plan(repo, {"a.py": "a\n"})
    plan = json.dumps({"groups": [{"message": "feat(a): add a", "files": ["a.py"]}]})
    _run([_script("execute-plan.sh")], cwd=repo, input_text=plan)
    _validate(repo)
    _run([_script("summarize.sh")], cwd=repo, input_text="{}")
    assert not (repo / "owned").exists()
