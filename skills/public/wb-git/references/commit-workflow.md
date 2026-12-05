# wb-git.commit workflow

## Canonical direct path

```text
explicit local-commit authorization
  -> current Agent verifies the explicit current-user instruction
  -> read stages.yaml#commit and prompts/commit.md
  -> bind canonical target_root, explicit scope and local Git effects in current context
  -> current Agent inspects only the detail required by that scope
  -> secret/conflict/index gate
  -> functional batches
  -> explicit pathspec staging and local commits
  -> per-batch and final readback
```

The direct Agent path accepts an explicit current-user local-commit instruction without `authorization_ref` or an
`AGENT_TASK_V1` envelope. It still verifies the unique repository, scope and authorization before any write and uses
the bundle message helper and all safety gates. It works without a model adapter and does not create path catalogs,
manifests, plan files, transcripts, Sessions, or durable Runs.

Structured delegation instead requires `AGENT_TASK_V1` and an opaque Host-provided `authorization_ref`, not proof that
authorization exists. The Host must validate current user intent before launch; the Skill and renderer never mint,
replace or validate the reference. Missing or invalid delegated fields must not downgrade to direct invocation.
The renderer remains a strict delegation helper, not a prerequisite for direct invocation.

The one `wb-git.commit` Stage accepts two explicit modes:

- `scope.mode=whole_worktree`, with no selector fields;
- `scope.mode=scoped`, with exactly one of non-empty literal `pathspecs` or `staged_only=true`.

## Optional headless adapter

The Host may explicitly pass the rendered self-contained task to an execution surface with equivalent tools,
authorization and data boundaries. Runner and profile selection belong to Host deployment configuration.

The adapter owns only execution transport. The Stage, prompt, authorization, Git effects and completion signals remain
owned by `wb-git`. A Host-specific whole-worktree compatibility wrapper outside this bundle may expose a shorter command
and delegate to this path. Its existing `side_effects=user_authorized` marker remains a compatibility envelope, not
authorization proof, and cannot be used to construct a scoped task.

Before start, a missing CLI or profile is an explicit unavailable result and the Host may use the canonical direct path.
After the semantic task starts, failure is terminal for that attempt: do not automatically replay it in another Agent,
because one or more commits may already exist.

## Agent procedure

1. Resolve and compare the actual Git root with `target_root`.
2. Read applicable repository instructions and a full status/name-status boundary snapshot. Read detailed diff according
   to scope: all selected changes for whole-worktree, selected literal paths for path scope, or staged diff only.
3. Before the first write, reject conflicts, an existing index lock, unexpected HEAD/branch drift and likely credentials.
4. For path scope, stop if any pre-staged content is outside the selection. For staged-only, never run `git add` and stop
   if the initial staged set is not one safe atomic batch.
5. For whole-worktree or path scope, group selected source, config, tests and documentation by independently
   understandable functional intent.
6. Stage only explicit literal paths, inspect the staged diff against task scope, and pipe the required message through
   the bundle's `commit-staged-message.sh`; invalid subject/body structure fails before commit creation.
7. Read back hash, subject, bullet body and remaining status after every commit.
8. Stop on unexpected drift; preserve completed commits and report the selected and out-of-scope remaining state.

The Agent does not edit source, run tests/builds/formatters/installers, access the network, push, or rewrite history.

## Failure semantics

- Failure before the first Git write: report no writes and preserve the complete worktree.
- Failure after one or more batches: report partial success, keep created commits, and list remaining changes.
- No changes: return no-op without an empty commit.
- Provider or transport success is not completion until Git readback satisfies the Stage output contract.
