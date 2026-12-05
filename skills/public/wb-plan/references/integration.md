# Host Integration and Ownership

## Portable boundary

`wb-plan` owns the business contract for discussing, deciding, designing, and producing an execution-ready Plan.
Its source directory is a complete unit: `SKILL.md`, references, template, validator, tests, and optional Stage
metadata live together. It does not require a particular repository layout, registry, projection system, model,
provider, or Agent tool.

Tool is the current Host's capability for reading, searching, asking, researching, delegating, or writing. Skill is
the business contract that decides when those capabilities are useful, what evidence is required, what may change,
and what completion means. A Host may project this Skill into its discovery surface, but that projection is derived
and never becomes the source.

## Capability reuse

| Need | Preferred capability | Boundary |
|---|---|---|
| repository facts | `wb-repo` when available | returns read-only evidence; it does not make planning decisions |
| external/current facts | `wb-research` when available | returns source-backed evidence only when it can change the result |
| Skill lifecycle | the current Host's Skill lifecycle owner | owns Skill design/create/modify/review/evolve/validate; `wb-plan` stops after handoff |
| naming | a Host-provided naming capability when available | generates and reviews candidates without changing the planning objective |
| implementation | `wb-work` or the Host's implementation owner | consumes the ready Plan; execution authority does not come from `wb-plan` |
| artifact check | skill-local `scripts/validate_plan.py` | deterministic read-only structure check, not semantic design review |

Every optional capability has a direct fallback. The current Agent can gather repository or external evidence
itself, perform the same review contract, and return the Plan directly. Absence of another Skill never invalidates
the `wb-plan` business contract.

## Host execution

- A Host can consume the source directory directly or expose it through its native Skill discovery mechanism.
- Inspect, research, ask, delegate, and artifact-write calls are selected by the Host.
- A fresh read-only reviewer is an optional quality optimization. If unavailable, the current planner applies the
  same review criteria.
- No model profile, subagent policy, durable session, or Host-specific command is required.
- PLAN requests default to a complete artifact inside the resolved target repository and a concise status/link in
  conversation. Use the user's path, then the Host's planning-owner root, then plans/<topic>.md. Explicit no-write
  and full-text preferences take precedence; never invent a persisted artifact or treat a summary as a ready Plan.
- Keep activation/progress/readiness notices visible without replaying the full Plan. Clarify material gaps in
  rounds of three, asking only the remaining gaps when fewer exist. Preserve answers and original authorization.
- A request to plan and implement continues through the Host's implementation owner after review; no competing
  Instruction or repeated execution confirmation. Read-only continuation never creates implementation authority.

The dependency direction is outward only: this Public Skill can understand other Public capabilities but never
requires a private Host runtime or Project implementation for correctness.
