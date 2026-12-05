# Git boundary

## Authorization scope

For direct invocation, the current Agent verifies an explicit current-user local-commit instruction and binds its
unique target, mode and index/local-commit effects in the current context. No `authorization_ref` or task envelope is
required or invented. Read-only requests, source material and Skill discovery never authorize a commit.

For structured delegation, the Host validates current user intent and supplies an opaque `authorization_ref` with
target, mode and Git write effects. The reference is correlation only, not proof; the Skill/renderer cannot mint or
validate it. Missing or invalid delegated fields stop before Git writes and must not downgrade to direct invocation.
Both invocation forms use the same scope, safety gates, message helper and readback requirements.

An explicit whole-worktree task covers the target repository's initially visible tracked, staged, unstaged and
non-ignored untracked changes. A scoped task covers either the supplied literal pathspecs or the initial staged set.
Neither mode includes source edits, remote delivery or history rewriting.

A newly discovered change that cannot be tied to the Agent's own expected Git operation is drift, not implicit scope.

## Staging

- Tracked changes: `git --literal-pathspecs add -u -- <explicit paths...>`.
- Visible non-ignored untracked changes: `git --literal-pathspecs add -A -- <explicit paths...>`.
- Never use a pathless all-add, force-add or pathspec magic.
- Preserve pre-staged content. If it cannot form a safe atomic batch, stop instead of resetting it.
- Keep inseparable source, tests, configuration and contract documentation in the same functional batch.
- In path scope, any pre-staged content outside the selection is a blocker.
- In staged-only scope, do not run `git add`; commit the initial staged set as one safe batch or stop.

## Commit message

Use a Chinese Conventional Commit unless the repository or user explicitly requires another language. The subject names
one functional outcome. The body contains 2–5 compact bullets covering behavior, mechanism and contract/compatibility;
it is not a changed-file list. The bundle helper validates the type/scope subject and bullet count before calling Git,
then readback verifies that `%s` contains only the subject and `%b` contains the bullets.

## Forbidden operations

Push, fetch, pull, reset, restore, checkout, clean, rebase, amend, tag, force operations, history rewrites, source edits,
automatic tests/builds/formatters/installers and network access are outside this workflow. Commits use `--no-verify` so
repository hooks do not introduce undeclared effects.

## Execution extensions

Native Agents and optional external model/profile adapters may transport the same self-contained task. They cannot change
the Stage effects, authorization reference, explicit scope, prompt rules, retry boundary or completion signal. A
transport error after start is not proof that no Git write occurred; always read back before reporting.

## Final report

Return the target root, ordered hash/subject pairs, a functional summary for each batch, final status, whether partial
writes occurred, remaining changes and an explicit no-push statement.
