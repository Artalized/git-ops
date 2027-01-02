# Changelog

## 0.2.0 - 2027-01-02

- `integrate` uses one name, "text conflicts", for what its first report shows: in the list of trial
  merges, in the merge order and in the label of the `check_only` input
- `optimize` keeps the changes you have not committed when it rewrites the branch you are on; it
  used to discard them. It stops when a merge, rebase, cherry-pick, revert or bisect is in progress
  on that branch, or when the branch got new commits during the run
- `clean-up` deletes a branch that its parent took with a merge commit; it used to keep it. It keeps
  a merged branch that other branches still build on or that work lands in
- A run of `integrate` that cannot ask for approval says that the target is unchanged and names the
  branch that holds the tested result
- Where the agent repaired a conflicted test file, the report of `integrate` says what was checked:
  recognized test names only, or nothing
- The notes of a release list what the release changed and give the install steps of the
  README, with `artalized pack add`. They used to give steps that the README no longer has
- `rebase` keeps the changes you make in the checkout after the rebase has finished; its last step
  used to discard changes to tracked files. While the rebase runs and conflicts are being
  resolved, do not stage or edit files there. It stops when a merge, rebase, cherry-pick, revert or
  bisect is in progress in the checkout, when you switched branches, or when the branch got new
  commits during the run
- `land` and `update` stop when a merge, rebase, cherry-pick, revert, patch series or bisect is in
  progress where they write; they used to switch the branch under it, and a failed run could abort
  it. A failed run takes back only its own merge or rebase and puts a detached HEAD back on its
  commit. When that would discard a change made in the meantime, it leaves the merge or rebase in
  place and says how to end it
- `optimize` no longer deletes a branch of your own that is named `<branch>-optimize`: it stops and
  asks you to rename it. For a branch that exists only on `origin` it stops in its first step and
  names the command that creates the local branch; it used to fail at the end
- `rebase` ends as failed when the rebase did not happen; it used to report success and push the
  unchanged branch when the agent gave up on a conflict. When `git rebase` fails on something
  other than a conflict, the run stops with git's own message; it used to start the agent. A
  second run in a checkout where a run is at work stops in its first step; it used to take over
  the first run, which then rebased the wrong branch
- `land` and `update` say where they left the checkout when they cannot put it back after a write
  that succeeded, and give the command that goes back. They used to end without a word, and a
  merge that you had started in the meantime was dropped
- `land` and `update` stop before they change anything when a file that git does not track, for
  example an ignored one, is in the place of a file that the run writes. Git used to
  overwrite or delete it
- `land`, `update` and `clean-up` use the branch when a tag has the same name. `land` and `update`
  used to say that the branch does not exist, or took another parent for it
- A release attaches `git-ops.versions.json`, the list of every released version with the
  Artalized range it supports and its signed declaration

## 0.1.0 - 2027-01-01

The first release, for Artalized 0.1.

- `commit` groups the changes of the working tree into atomic conventional commits and pushes them.
  By default, commits made while you are on the main branch are put beside the branch and are not
  pushed
- `rebase` rebases a branch onto its target, and an agent resolves conflicts
- `optimize` rewrites the history of a branch into clean conventional commits, and verifies that the
  tree is unchanged
- `land` lands one branch in its parent branch, after a dry run, your tests and an AI review
- `update` brings the parent's commits into one branch, with the same checks
- `clean-up` deletes local branches that were squashed into their parent branch, and prints the
  command that brings each one back
- `integrate` merges several branches into a target one at a time and tests after each merge. The
  target moves only after you approve the report
- The release is signed with the Artalized publisher key, and `artalized pack add` verifies the
  signature before anything is unpacked
