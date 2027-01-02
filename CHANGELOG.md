# Changelog

## Unreleased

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
