---
plan_id: wb-skill-control-plane-followup-v1
plan_state: superseded
complexity: deep
review_status: pass
blocking_questions: 0
decision_complete: true
execution_ready: true
source_of_truth: false
updated_at: 2026-08-27
superseded_by: documents/designs/contracts/workbench-skill-scope-projection-contract.md
---

# Plan: Workbench Skill Control Plane Follow-up

## Objective

Close the consistency, lifecycle, data-boundary, and runtime gaps left by the 2026-08-27 `wb-*` Skill control-plane refactor, so routing behavior, owner documentation, schemas, scaffolding, planning artifacts, and compatibility artifacts describe and enforce one coherent system.

## Background

The refactor replaced the retired `wb-design` workflow with:

- `wb-plan` for ordinary non-Skill discussion, decision, design, and planning.
- `wb-create-skill` for the Workbench Skill lifecycle.
- `wb-repo` for read-only historical design evidence.
- A v2 control plane in `configs/skills.yaml`.
- Generated compatibility views consumed by current router, model-execution, projection, and native-subagent runtimes.

The architectural direction is sound, but the first implementation left several gaps:

1. `wb-learning`, `wb-lifecycle`, and `wb-finalize` are internal or operator-facing services, while their owner documentation still advertises broad natural-language triggers.
2. `wb-session` now requires an explicit host-runtime object, but migration guidance is incomplete.
3. Current `documents/designs/INDEX.md` still describes and instructs use of a retired `wb-design` manager command.
4. `wb-plan` may persist an artifact, but does not declare a data owner or enforce an output boundary.
5. Control-plane validation and runtime routing normalize exact phrases with different algorithms.
6. Generic skill scaffolding can start creating a root `wb-*` Skill that cannot pass the required intent-family contract.
7. `permissions`, `visibility`, and `invocation` are policy metadata, not a complete authorization system.
8. Runtime still reads generated compatibility artifacts; source-mode consumption needs staged parity tests.

This artifact is the single follow-up source of truth. Execution agents must not create a competing implementation plan or redesign owner boundaries without updating it first.

## Requirements

- R1: Every user-visible trigger documented by a `wb-*` Skill matches its real deterministic, semantic, explicit, continuation, or automatic routing surface.
- R2: Internal and operator services do not re-enter the ordinary semantic candidate pool.
- R3: Retired `wb-design` manager behavior is not advertised as current.
- R4: Historical `documents/designs/**` evidence remains unmodified.
- R5: `wb-plan` artifacts have a declared owner, bounded output roots, and deterministic path validation.
- R6: Exact-phrase normalization has one shared implementation used by source validation, runtime routing, and scaffolding.
- R7: Generic scaffolding does not create root `wb-*` Skills until the complete lifecycle registration contract is supported.
- R8: Policy metadata is not presented as a complete ACL or authorization engine.
- R9: Router source-mode consumption preserves compatibility behavior until all consumers migrate and parity is proven.
- R10: Implementation protects unrelated dirty worktree state.

## Scope

### In Scope

- Routing and documentation alignment for `wb-learning`, `wb-lifecycle`, `wb-finalize`, and `wb-session`.
- Safe read-only exact phrases for lifecycle inspection.
- Current documentation cleanup for the retired `wb-design` manager.
- `wb-plan` artifact data contract and path validation.
- Shared routing normalization.
- Scaffolder rejection of generic root `wb-*` creation.
- Clarification of current policy-metadata semantics.
- Staged direct consumption of `configs/skills.yaml` by the router.

### Out of Scope

- Restoring `wb-design` or its stateful workflow.
- Rewriting historical design contracts or metadata.
- Implementing a complete permissions ACL or actor-identity system.
- Deleting generated compatibility artifacts.
- Changing model profiles, external services, or remote systems.
- Git delivery, push, deployment, or final implementation verification.
- Modifying the unrelated `guanlan/outputs/stock/daily/2026-08-27/` worktree entry.

## Constraints

- `configs/skills.yaml` remains the only human-maintained global Skill control plane.
- Generated compatibility artifacts continue to pass drift checks.
- `wb-model` and `wb-subagent` remain internal adapters, not business owners.
- `wb-git` and `wb-session` remain high-risk routing surfaces with zero-false-positive requirements.
- Project writes resolve a valid project id before persistence.
- `wb-plan` writes only planning artifacts and does not modify implementation, configuration, deployment, or test assets.
- Validation uses the repository selector for task-owned files; full-repo validation requires a separate explicit request.

## Current State

The following facts describe the repository when this plan was authored; the
execution record below records any later implementation state.

- `configs/skills.yaml` declares 16 root `wb-*` Skills and 19 project-domain compatibility Skills.
- The control plane declares 11 Stage policies.
- The routing surface has 48 exact routes and 167 complete phrases.
- `wb-design` source, controller, manager, schema, command, and manager registration are deleted.
- `wb-learning`, `wb-lifecycle`, and `wb-finalize` use semantic routing value `never`.
- `wb-session` is host-scoped through an object gate.
- `wb-plan` has no `owner` or `data` declaration.
- Control-plane and router phrase-normalization implementations differ; `scaffold_skill` already imports `normalize_phrase` from `apps/agent/skill_router.py`, so the duplicate implementation exists only in the control-plane validator.
- `scaffold_skill` can register a public root `wb-*` Skill without assigning it to an intent family, automatic surface, or explicit-only surface.
- Current documentation (`documents/README.md`, `workbench/wb-chat/references/workbench-skill-map.md`) still says `wb-plan` writes artifacts to user-selected paths, which conflicts with the bounded-roots decision D5.
- This plan itself lives under `documents/refactors/`, outside the output roots D5 declares; without grandfather semantics T5 would make this artifact unrevisable by its own correction flow.

## Research Findings

- The routing evaluation expects ordinary retrospective language such as “复盘并优化自己” to remain with `wb-chat`, confirming that broad `wb-learning` semantic routing is not the target behavior.
- `rules/routing-policy.md` describes lifecycle maintenance as exact or explicit, while `workbench/wb-lifecycle/SKILL.md` still advertises broader phrases such as “Repo 瘦身” and “项目瘦身”.
- `documents/designs/INDEX.md` provides retired `wb-design doctor` commands even though the command registry no longer contains `wb-design`.
- `workbench/wb-plan/scripts/validate_plan.py` validates structure and task dependencies but not an allowed artifact path.
- `apps/agent/scaffold_skill.py` validates routing after writing, so an incomplete root `wb-*` registration eventually rolls back rather than failing before any write.
- Verified normalization divergence (2026-08-27): the router (`apps/agent/skill_router.py:48`) applies NFKC + casefold + terminal-punctuation removal, while the control-plane validator (`apps/agent/skill_control_plane.py:306`) uses only `" ".join(casefold().split()).rstrip(...)`. For `"Repo瘦身"` vs `"Ｒｅｐｏ瘦身"` the validator sees two distinct strings (no conflict reported) while the router normalizes both to the same key (runtime ambiguity). Current phrases do not trip this, so the gate is silently ineffective rather than failing today. `scaffold_skill.py:17` already reuses the router function; only the control-plane validator needs migration.
- Current `wb-plan` path wording conflict: `documents/README.md:7` and `workbench/wb-chat/references/workbench-skill-map.md:22` state artifacts go to user-selected paths, and `workbench/wb-plan/SKILL.md:162-163` allows any explicitly confirmed output path; all three predate the D5 bounded-roots decision.
- The validation selector has no markdown→`plan-artifact check` route, so grandfather behavior for `documents/refactors/` must be defined in the validator and `wb-plan` persistence flow itself, not in selector wiring.

## Decisions

### D1: Ordinary retrospective stays with `wb-chat`

- Decision: Ordinary “复盘”, “优化自己”, and “让你更懂我” requests route to `wb-chat`; `wb-learning` is reserved for governance operations, explicit invocation, active continuation, scheduled review, or authorized promotion.
- Rationale: This matches the current internal-service policy and evaluation expectation while preventing unreviewed learning-state changes.
- Alternatives: Restore broad semantic routing to `wb-learning`; keep documentation inconsistent with runtime.
- Consequences: Users must use explicit governance language or `$wb-learning` for the internal service, while ordinary discussion remains lightweight.
- Source: Current `configs/skills.yaml` policy and routing-evaluation dataset.

### D2: Lifecycle operations remain exact or explicit

- Decision: Keep `wb-lifecycle` out of semantic routing. Retain precise read-only phrases such as “预览可归档数据”, “扫描项目历史数据”, and “查看项目瘦身状态”; archive, restore, and cleanup remain operator-gated.
- Rationale: Vague “项目瘦身” can be a question, proposal, or destructive operation and should not directly invoke a data service.
- Alternatives: Restore all previous lifecycle phrases; leave documentation broader than the routing surface.
- Consequences: Safe inspection remains convenient while mutations require explicit gates.
- Source: Current routing policy and `wb-lifecycle` owner contract.

### D3: Finalization remains automatic or explicit

- Decision: `wb-finalize` does not return to ordinary semantic routing. It is reached through owner closeout, active continuation, internal handoff, or explicit invocation.
- Rationale: A TaskRecord is persistent state and should not be created by a generic summary request.
- Alternatives: Restore natural-language finalization routes.
- Consequences: Explicit finalization is less discoverable but safer.
- Source: Current internal-service policy and closeout contract.

### D4: Host scope remains object-gated

- Decision: Generic “会话” or “session” wording does not select `wb-session`; the input must identify sn-cli or Workbench runtime/service objects.
- Rationale: Host operations are local runtime actions and must not compete with ordinary conversation or source-code work.
- Alternatives: Use broad keyword routing.
- Consequences: Users must name the runtime object, but false positives fall.
- Source: Current `wb-session` scope and object gate.

### D5: Plans use bounded outputs, not design storage

- Decision: Persisted plans are execution-preparation artifacts under `outputs/<project>/wb-plan/` or `outputs/global/wb-plan/`; they do not automatically become `documents/designs` contracts. `documents/refactors/` is a grandfathered legacy root: existing artifacts there (including this plan and `skill-taxonomy-current-state.md`) remain revisable in place via the plan-correction flow, but no new plan file may be created there.
- Rationale: A plan is process output, not immutable historical architecture evidence, and must not recreate the retired pending-design lifecycle. Grandfathering keeps this artifact correctable after T5 lands; without it T5 would block its own correction flow.
- Alternatives: Allow arbitrary user paths; store plans as design contracts; migrate existing `documents/refactors/` artifacts into the new roots during this plan.
- Consequences: A user may choose a filename or subordinate path inside the declared roots, but not a root outside the declared contract or a new file in the legacy root. Existing artifacts outside declared roots are not migrated in this plan.
- Source: `wb-plan` owner contract and repository data-owner rules.

### D6: Generic scaffolding rejects root `wb-*` names first

- Decision: Generic scaffolding fails before dry-run or write when a new name starts with `wb-`, directing the user to the complete `wb-create-skill` lifecycle.
- Rationale: Root platform Skills require taxonomy, intent-family, scope, permission, Stage, route-kind, test, and rollback decisions that generic scaffolding does not collect.
- Alternatives: Add full root-Skill scaffold options immediately.
- Consequences: The immediate path is stricter; full lifecycle scaffolding can be designed separately.
- Source: Current router intent-family invariant and scaffold behavior.

### D7: Compatibility artifacts retire only after parity

- Decision: Add router source-mode consumption first, keep generated artifacts, and migrate other consumers only after parity tests pass.
- Rationale: A single large removal makes rollback and behavior comparison difficult.
- Alternatives: Delete compatibility artifacts after router source mode; keep all consumers on generated files indefinitely.
- Consequences: Migration is incremental and auditable.
- Source: Current generated-artifact drift checks and caller map.

## Proposed Design

The follow-up preserves the new owner taxonomy while making its guarantees explicit:

### Authoritative Routing Matrix

| Skill | Natural language | Exact route | Explicit invocation | Continuation | Automatic/internal |
|---|---|---|---|---|---|
| `wb-learning` | Ordinary retrospective stays with `wb-chat` | Candidate list/show/approve/reject governance phrases | `$wb-learning`, followed by owner gates | Active learning/governance owner only | Scheduler and governance review |
| `wb-lifecycle` | Vague slimming consultation stays with `wb-chat` or `wb-plan` | “预览可归档数据”, “扫描项目历史数据”, “查看项目瘦身状态” | `$wb-lifecycle`; archive and restore require operator gates | Active authorized maintenance owner only | Monthly scheduler |
| `wb-finalize` | Ordinary summary stays with `wb-chat` | None | `$wb-finalize`, followed by closeout gates | Active owner or pending feedback | Owner-result closeout and learning evidence resolution |
| `wb-session` | Generic session wording stays with `wb-chat` | Explicit sn-cli or Workbench runtime-object phrases | `$wb-session`, not cwd/project-scoped | Active runtime owner only | None |

1. A routing matrix becomes the source for documentation and regression tests.
2. Internal services remain outside semantic candidacy and expose only exact, explicit, continuation, or automatic paths.
3. Historical design evidence remains read-only and is no longer associated with a live manager command.
4. `wb-plan` receives a data contract with global and project output roots and a validator that enforces path containment and ready-plan metadata.
5. Routing normalization moves to one shared module used by validation, routing, and scaffolding.
6. Generic scaffolding fails closed for root `wb-*` names.
7. Metadata documentation distinguishes policy classification from executable authorization.
8. The router gains a source mode that produces a policy view identical to the generated compatibility view; later consumers migrate one at a time.

Failure in any invariant stops the affected task. The executor returns evidence to planning, updates this artifact, and resumes only from the earliest invalidated task.

## Execution Plan

### T1: Define the authoritative routing matrix

- Objective: Establish one table defining natural-language, exact, explicit, continuation, and automatic behavior for every affected Skill.
- Depends on: none
- Context: Current control-plane policy already implements the target direction, but the behavior is spread across YAML, rules, Skill documents, and tests.
- Affected components: `documents/refactors/wb-skill-control-plane-followup-plan.md`, `configs/skills.yaml`, affected `wb-*` Skill documents, `rules/routing-policy.md`, `rules/core-routing.md`, and `workbench/wb-chat/references/workbench-skill-map.md`.
- Changes: Record positive and negative examples for ordinary retrospective, lifecycle inspection, finalization, and host-runtime operations before implementation changes.
- Inputs: Current control-plane policy, routing-evaluation cases, and owner contracts.
- Outputs: A matrix that maps each affected request class to exactly one entry path.
- Acceptance: AC1, AC2
- Verification: V1
- Risks: Treating implementation drift as intended behavior without evidence.
- Parallelizable: no

### T2: Share exact-phrase normalization

- Objective: Make source validation, runtime routing, and scaffolding use one Unicode-safe normalization function.
- Depends on: T1
- Context: The router applies NFKC while the control-plane validator uses a simpler local algorithm. `scaffold_skill.py` already imports the router function, so the only duplicate to migrate is the control-plane validator's local algorithm; the scaffold side is an import switch plus regression coverage, not a rewrite.
- Affected components: New `apps/agent/routing_normalization.py`, `apps/agent/skill_router.py`, `apps/agent/skill_control_plane.py`, `apps/agent/scaffold_skill.py`, and related tests.
- Changes: Move `normalize_phrase` into one shared module; have the router re-export or consume it; replace the control-plane validator's local normalization; switch the scaffold import to the shared module with unchanged behavior.
- Inputs: Current router and control-plane normalization behavior.
- Outputs: One reusable normalization function and regression tests for full-width text, punctuation, whitespace, and cross-component conflicts, including the verified `"Repo瘦身"` / `"Ｒｅｐｏ瘦身"` conflict pair.
- Acceptance: AC3, AC4
- Verification: V2
- Risks: Import cycles or accidental route-matching changes.
- Parallelizable: yes

### T3: Implement routing and documentation alignment

- Objective: Bring Skill documents, rules, prompts, control-plane phrases, and evaluation datasets into agreement with the routing matrix.
- Depends on: T1, T2
- Context: The main user-visible inconsistency is broad documentation for services whose semantic policy is `never`.
- Affected components: `configs/skills.yaml`, affected `wb-*` Skill documents, `workbench/wb-chat/**`, `rules/routing-policy.md`, `rules/core-routing.md`, and routing tests.
- Changes: Update triggers and negative examples, retain only safe lifecycle-inspection phrases, and add regression cases for ordinary retrospective, vague lifecycle, finalization, and host-runtime inputs.
- Inputs: The T1 matrix and shared normalization implementation.
- Outputs: Consistent owner documentation and deterministic routing behavior.
- Acceptance: AC5, AC6, AC7
- Verification: V3
- Risks: Breaking users who relied on broad natural-language entry points.
- Parallelizable: no

### T4: Close `wb-design` retirement documentation

- Objective: Remove current instructions that point to the deleted `wb-design` manager while preserving historical evidence.
- Depends on: T1
- Context: The command registry no longer contains `wb-design`, but current design-index documentation still exposes manager commands.
- Affected components: `documents/designs/INDEX.md`, `documents/README.md`, current rules and Skill references, and control-plane regression tests.
- Changes: Describe historical designs as read-only `wb-repo` evidence, remove live manager claims and commands, and add a current-document regression check.
- Inputs: Current command registry and deleted-controller evidence.
- Outputs: Current documentation with no executable `wb-design` manager path.
- Acceptance: AC8, AC9
- Verification: V4
- Risks: Accidentally rewriting historical contracts while cleaning current documentation.
- Parallelizable: yes

### T5: Add the `wb-plan` data contract

- Objective: Give persisted plans a declared owner, bounded roots, and deterministic path validation.
- Depends on: T1
- Context: `wb-plan` currently permits artifact persistence without a data declaration. Current documentation (`documents/README.md:7`, `workbench/wb-chat/references/workbench-skill-map.md:22`, `workbench/wb-plan/SKILL.md:162-163`) still advertises user-selected output paths that predate the bounded-roots decision.
- Affected components: `configs/skills.yaml`, `apps/workspace/skill_access.py`, `apps/workspace/conf/managers.yaml`, `workbench/wb-plan/**`, `workbench/wb-work/SKILL.md`, `documents/README.md`, `workbench/wb-chat/references/workbench-skill-map.md`, and related tests.
- Changes: Declare project and global output roots plus a global run journal; add scope and path metadata; validate containment, symlink escape, readiness, and project consistency; implement the `documents/refactors/` grandfather rule (existing artifacts revisable in place, new plan files there rejected); align current path wording in `documents/README.md` and the skill map with bounded roots plus subordinate user paths.
- Inputs: Existing plan validator, data-owner policy, and project-scope rules.
- Outputs: Valid project/global plan fixtures, rejected escape/draft fixtures, and accepted legacy-root revision / rejected legacy-root creation fixtures.
- Acceptance: AC10, AC11, AC12, AC22
- Verification: V5
- Risks: Conflicting with a user’s existing arbitrary artifact path.
- Parallelizable: yes

### T6: Make generic scaffolding fail closed for root `wb-*`

- Objective: Prevent generic scaffolding from starting an incomplete root platform-Skill registration.
- Depends on: T1
- Context: The router requires a public root `wb-*` Skill to belong to an intent family, automatic surface, or explicit-only surface.
- Affected components: `apps/agent/scaffold_skill.py`, `apps/agent/tests/test_wb_create_skill_scaffold.py`, and lifecycle documentation.
- Changes: Reject names beginning with `wb-` before dry-run or write and direct the user to the complete `wb-create-skill` workflow.
- Inputs: Current scaffold flow and router invariant.
- Outputs: A clear pre-write failure and unchanged project-skill scaffolding.
- Acceptance: AC13, AC14
- Verification: V6
- Risks: Over-blocking a legitimate future root platform Skill.
- Parallelizable: yes

### T7: Clarify metadata semantics

- Objective: Document what `permissions`, `visibility`, and `invocation` currently enforce and what they do not.
- Depends on: T1
- Context: These fields are control-plane metadata but not a complete authorization system.
- Affected components: `configs/README.md`, control-plane schema descriptions, Skill contract references, and the current routing map.
- Changes: State that execution authorization still depends on grants, owner contracts, data policy, and manager gates; define permissions machineization as separate future work.
- Inputs: Current consumers of routing, scope, invocation, and write policy.
- Outputs: Accurate policy-metadata documentation.
- Acceptance: AC15, AC16
- Verification: V7
- Risks: Leaving ambiguous fields that future contributors over-trust.
- Parallelizable: yes

### T8: Add router source mode with parity

- Objective: Let the router build its policy view directly from `configs/skills.yaml` without removing compatibility artifacts.
- Depends on: T2, T3
- Context: Runtime routing currently reads a generated compatibility file.
- Affected components: `apps/agent/skill_control_plane.py`, `apps/agent/skill_router.py`, API routing callers, and router/control-plane tests.
- Changes: Add a source-mode loader and compare routes, aliases, policies, families, eligibility, and scope behavior with compatibility mode.
- Inputs: Valid v2 control plane and generated routing view.
- Outputs: A parity-tested source mode with generated drift checks intact.
- Acceptance: AC17, AC18
- Verification: V8
- Risks: Subtle policy-view divergence during migration.
- Parallelizable: no

### T9: Migrate remaining compatibility consumers

- Objective: Move execution, projection, and native-subagent policy consumers to source mode one at a time.
- Depends on: T8
- Context: Generated artifacts still provide required compatibility behavior.
- Affected components: `apps/agent/skill_execution.py`, `apps/agent/model_dispatch.py`, `apps/agent/skill_projection.py`, `workbench/wb-subagent/`, and related tests.
- Changes: Add source-mode loaders and parity tests for each consumer while retaining generated outputs.
- Inputs: Router source-mode design and current caller inventory.
- Outputs: Incremental consumer migration without artifact removal.
- Acceptance: AC19, AC20
- Verification: V9
- Risks: Hidden assumptions in headless or projection callers.
- Parallelizable: partially

### T10: Perform final scoped review

- Objective: Confirm all changed files are task-owned, validated, and accurately reported.
- Depends on: T3, T4, T5, T6, T7, T8, T9
- Context: The worktree already contains an unrelated Guanlan output entry.
- Affected components: All task-owned files and Git status.
- Changes: Review the complete diff, run selector-chosen validation, and record unresolved limitations without claiming unrelated work.
- Inputs: Final diff and validation selection.
- Outputs: A factual completion report and clear handoff.
- Acceptance: AC21
- Verification: V10
- Risks: Mixing unrelated dirty state into the task.
- Parallelizable: no

## Dependencies

```text
T1
├── T2
│   └── T3
│       └── T8
│           └── T9
├── T4
├── T5
├── T6
└── T7

T10 depends on T3, T4, T5, T6, T7, T8, and T9
```

## Acceptance Criteria

- AC1: The authoritative routing matrix covers every affected Skill and entry mechanism.
- AC2: Natural-language, exact, explicit, continuation, and automatic entry paths are mutually consistent.
- AC3: Exact-phrase normalization has one shared implementation.
- AC4: Unicode-equivalent phrase conflicts fail control-plane validation.
- AC5: Owner documentation advertises only real routing surfaces.
- AC6: Ordinary natural language does not enter internal operator services.
- AC7: Routing evaluation meets configured thresholds with zero high-risk false positives.
- AC8: Current documentation contains no executable `wb-design` manager path.
- AC9: Historical design contracts remain unmodified.
- AC10: `wb-plan` has no implicit arbitrary-write path.
- AC11: Project and global plan output roots are machine-resolvable.
- AC12: Path escapes and non-ready plans fail validation.
- AC13: Generic scaffolding rejects root `wb-*` names before write.
- AC14: Existing project-domain scaffolding remains usable.
- AC15: Metadata documentation does not claim a complete ACL.
- AC16: Future permissions enforcement has a clear non-goal boundary.
- AC17: Router source mode and compatibility mode produce identical policy behavior.
- AC18: Generated-artifact drift checks remain effective.
- AC19: Migrated runtime consumers resolve policy directly from source.
- AC20: Compatibility artifacts remain available for parity and rollback.
- AC21: Unrelated dirty worktree state is preserved.
- AC22: Current documentation no longer advertises arbitrary user-selected plan paths, and the `documents/refactors/` grandfather rule accepts in-place revision of existing plan artifacts (including this plan) while rejecting creation of new plan files there.

## Verification Strategy

- V1 (AC1, AC2): Review the matrix against control-plane policy, owner contracts, and evaluation cases before implementation.
- V2 (AC3, AC4): Run control-plane validation, router validation, and shared-normalization regression tests.
- V3 (AC5, AC6, AC7): Run router checks, semantic evaluation, chat-router tests, and affected Skill regression tests.
- V4 (AC8, AC9): Run a restricted current-document search for live `wb-design` commands and inspect the historical-file diff.
- V5 (AC10, AC11, AC12, AC22): Validate valid project/global fixtures and rejected escape/draft fixtures with `plan-artifact check`; confirm the legacy root accepts revision of an existing artifact and rejects a new plan file; grep current documentation for stale user-selected-path wording.
- V6 (AC13, AC14): Run scaffold tests for root rejection and existing project-skill creation.
- V7 (AC15, AC16): Review schema/configuration documentation and run control-plane validation.
- V8 (AC17, AC18): Compare source-mode and compatibility-mode policy views and run generated-artifact drift checks.
- V9 (AC19, AC20): Run execution, dispatch, projection, and subagent parity tests while generated outputs remain present.
- V10 (AC21): Review `git status --short`, the complete task-owned diff, and selector output before reporting completion.

## Risks

- Broad natural-language entry points become less discoverable; mitigate with explicit examples, retained `$skill` entry, and clear negative cases.
- Bounded plan roots may conflict with historical user-selected paths; mitigate by allowing subordinate user paths inside declared roots, grandfathering `documents/refactors/` for in-place revision (including this plan's own correction flow), and not migrating old artifacts in this plan.
- Source mode may diverge from generated mode; mitigate with mandatory parity tests and retained compatibility outputs.
- Metadata clarification may be mistaken for completed authorization work; mitigate by explicitly deferring permissions-ACL enforcement.
- Large routing changes may obscure review intent; mitigate by delivering routing alignment, retirement cleanup, plan contract, and scaffold protection in separate functional batches.

## Assumptions

- A1: Ordinary retrospective discussion remains with `wb-chat`; if false, T1 and T3 require redesign.
- A2: Vague lifecycle requests do not directly invoke operator services; if false, additional exact or gated phrases are needed.
- A3: `wb-finalize` remains automatic or explicit rather than semantic; if false, its internal-service policy must be revisited.
- A4: Plans are process outputs rather than persistent architecture contracts; if false, the output-root design must be replaced before T5.
- A5: Historical design files remain immutable evidence; an authorized migration requires a separate data-owner plan.
- A6: The existing untracked Guanlan output is unrelated and remains untouched.

## Execution Record

- 2026-08-27: T1–T10 were implemented in the current working tree.
- Routing matrix semantics were applied to `wb-learning`, `wb-lifecycle`,
  `wb-finalize`, and `wb-session`; two safe read-only lifecycle phrases were added.
- Current `wb-design` manager instructions were removed without modifying historical
  contract evidence.
- `wb-plan` now declares project/global output roots, a global run journal, manager
  registration, path metadata, containment checks, symlink rejection, and a content digest.
- Exact-phrase normalization moved to `apps/agent/routing_normalization.py`.
- Generic scaffolding rejects root `wb-*` names before dry-run or write.
- Router, execution, projection, and repository-mode native-subagent consumers can resolve
  policy directly from `configs/skills.yaml`; generated compatibility artifacts remain
  present and drift-checked.
- Repository-managed local projection was refreshed to the current index/config:
  13 links created, 77 refreshed, and 3 retired `wb-design` links pruned. The subsequent
  projection check passed.
- Validation completed for Python compilation, control-plane validation and generated drift,
  skill index/doctor, deterministic routing, execution policy, projection parity, routing
  tests/regression/evaluation, plan artifact validation, rules doctor, learning/finalize
  checks, config doctor, workspace layout, and the task-file validation selector.
- No Git commit or push was performed. The unrelated
  `guanlan/outputs/stock/daily/2026-08-27/` worktree entry remains untouched.

## Handoff

- Review status: PASS
- Start with: T1
- Fixed decisions: D1, D2, D3, D4, D5, D6, D7
- Remaining assumptions: A1, A2, A3, A4, A5, A6
- Do not redesign: Owner taxonomy, internal-service routing exclusion, bounded plan outputs, historical-design immutability, or staged compatibility migration.
- Plan correction: Stop the affected task on material fact conflict, return evidence to planning, update this artifact, and resume from the earliest invalidated task.
