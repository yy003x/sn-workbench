---
plan_id: <stable-kebab-id>
plan_state: ready
complexity: <light|standard|deep>
review_status: pass
blocking_questions: 0
decision_complete: true
execution_ready: true
source_of_truth: true
execution_policy: continuous | checkpoint | manual
updated_at: <YYYY-MM-DD>
scope: project | global
project_id: <project-id-for-project-scope>
artifact_path: <repo-relative-path>
---

# Plan: <title>

## Objective

<What outcome this plan delivers and why it matters.>

## Background

<Only context the execution agent needs. Delete when unnecessary.>

## Requirements

- R1: <Required observable behavior.>

## Scope

### In Scope

- <Included capability, component, data, or migration.>

### Out of Scope

- <Explicit non-goal that prevents scope drift.>

## Constraints

- <Relevant compatibility, security, cost, time, ownership, or platform constraint.>

## Current State

- <Observed fact with source path or evidence ID.>

## Research Findings

- <Observed fact / inference / recommendation and evidence reference. Delete when unnecessary.>

## Decisions

### D1: <Topic>

- Decision: <Selected direction.>
- Rationale: <Why.>
- Alternatives: <Material alternatives considered.>
- Consequences: <Trade-offs and constraints introduced.>
- Source: <User decision or evidence reference.>

## Proposed Design

<Describe only relevant architecture, boundaries, interfaces, state/data flow, failure handling, migration,
compatibility, security, rollout, or rollback.>

## Execution Plan

### T1: <Outcome-oriented task name>

- Objective: <Independently understandable result.>
- Depends on: none
- Context: <Facts needed by this task. Delete when unnecessary.>
- Affected components: <Paths, modules, APIs, schemas, data, or docs.>
- Changes: <Required behavior and contract changes.>
- Inputs: <Required artifacts. Delete when unnecessary.>
- Outputs: <Concrete artifacts or observable results.>
- Side effects: none | <Local/remote mutations this task may perform.>
- Required authorization: <Exact objective, targets, data, audience and effects the executor must verify.>
- Authorization provenance: not-granted-by-plan | current-user-intent:<opaque-ref> | upstream-handoff:<authorization-ref>
- Preconditions: <Facts and machine gates that must hold before apply.>
- Recovery/readback: <How to resume safely and prove resulting state.>
- Completion evidence: <Concrete receipt or readback that marks this task complete.>
- Acceptance: AC1
- Verification: V1
- Risks: <Task-specific risk. Delete when unnecessary.>
- Parallelizable: no

## Dependencies

```text
T1
└── T2
```

## Acceptance Criteria

- AC1: <Observable success condition.>

## Verification Strategy

- V1 (AC1): <Strongest practical repeatable evidence method; define only, do not execute here.>

## Risks

- <Material risk and mitigation. Delete when unnecessary.>

## Assumptions

- A1: <Non-blocking assumption and impact if false. Delete when none.>

## Open Questions

- <Only non-blocking question; delete section when none.>

## Handoff

- Review status: PASS
- Start with: T1
- Fixed decisions: D1
- Remaining assumptions: A1 | none
- Do not redesign: <Decisions the execute agent must preserve.>
- Plan correction: Stop affected tasks on material fact conflicts, return evidence to planning, update this Plan,
  then resume from the earliest invalidated task.
