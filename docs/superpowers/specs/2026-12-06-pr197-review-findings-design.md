# PR #197 Review Findings — Design

## Intent

Address the three still-valid CodeRabbit findings on PR #197 without changing
unrelated behavior. Work on the PR head, preserve existing workspace changes,
and push the verified fixes to the PR branch.

## Scope

1. Restrict the legacy OpenCode uninstall target to a recognized V1 path; keep
   V2 paths and arbitrary paths protected from recursive deletion.
2. Refresh shared runtime skills only after the APM stage passes validation.
   Remove stale entries only when they can be identified as previously
   APM-managed; preserve unrelated skills.
3. Make the CI contract parser distinguish command arguments from shell
   redirection operands when checking frozen/locked flags.

## Non-goals

- Do not implement other findings from PR #197.
- Do not resolve review threads or make unrelated documentation/code changes.
- Do not run the full CodeRabbit review loop unless requested.

## Approaches

- **Targeted sequential fixes (selected):** add a regression test, apply the
  smallest safe change, verify, then commit each finding separately. This keeps
  review and rollback boundaries clear.
- **Shared refactor:** redesign uninstall, runtime deployment, and CI command
  parsing together. Rejected because the findings touch independent contracts
  and this would enlarge the approved scope.

## Validation and delivery

Run focused tests for each finding before its commit, then the relevant
integrity/full test suite and `git diff --check`. Push the resulting commits to
the existing PR branch only after all verification succeeds. Do not alter or
discard pre-existing workspace changes.
