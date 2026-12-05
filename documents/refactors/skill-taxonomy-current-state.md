# Workbench Skill Taxonomy Current State

## Current invariant

```text
Public Skill owns WHAT.
Agent Host / Workbench policy decides HOW.
```

Public Skill correctness consists of its instructions, owner-local `stages.yaml`, prompts, schemas, references,
validators and declared effects/completion. `wb-subagent` and `wb-model` are optional execution extensions, not
business dependencies.

## Fact owners

| Fact | Canonical owner |
| --- | --- |
| Skill structure Scope/dependency, taxonomy, visibility, routing eligibility, exact route, business scope and data roots | `configs/skills.yaml` |
| Business Stage contract and delegation semantics | owning Source 的 `stages.yaml` |
| Business prompt/schema/reference/validator | `public/<skill>/`、`workbench/<skill>/` 或 `skills/<project>/<skill>/` |
| Codex/Claude native tool and quality mapping | `workbench/wb-subagent/config/hosts.yaml` |
| Generic headless quality profiles | `workbench/wb-model/config/profiles.yaml` |
| Optional Workbench deployment optimization | `workbench/wb-model/config/overrides.yaml` |
| Generated routing compatibility view | `apps/agent/conf/skill-routing.yaml` |
| Host discovery Projection | `wb-create-skill` owned env-declared `<HOST_HOME>/skills` symlink + surface-local manifest；`.agents/skills` 仅显式 opt-in |

Retired live artifacts are `configs/skills-execution.yaml`,
`apps/agent/conf/schemas/skill-execution.schema.json`, `apps/agent/conf/skill-runtime.yaml` and
`workbench/wb-subagent/config/stages.json`. Validation fails if any returns.

## Portable Stage catalog

`portable-skill-stages/v1` currently has 5 owners and 10 Stages:

| Owner | Stages |
| --- | --- |
| `wb-chat` | `respond` |
| `wb-repo` | `inspect`, `investigate`, `health_scan`, `understand_evidence`, `understand_report` |
| `wb-git` | `commit` |
| `wb-learning` | `review_synthesis` |
| `lark-report-flow` | `daily_workflow`, `weekly_workflow` |

Required business fields are `description`, `effects`, `delegation` and `completion`. `execution_hints` is optional;
when absent, request builders use neutral defaults. Mandatory isolation or durability belongs to
`execution_requirements`, never hints.

Forbidden Stage fields include `executor`, `provider`, `model`, `profile`, `tool`, `reasoning_effort`, `transport`
and `adapter`. A Stage describes what it is and how it may run better, never who must execute it.

## Extension contracts

### wb-subagent

Consumes `SubagentRequest/v2`. The request is self-contained and its digest binds prompt, delegation, hints,
requirements, effects and completion. `source.skill/source.stage` is identity only and cannot select policy.
Resolution validates effects/requirements, detects one native Host, maps generic quality and returns a launch plan.

### wb-model

Consumes `ModelExecutionRequest/v1`. It first maps generic quality through `profiles.yaml`, then may apply a bounded
source-keyed deployment override. Overrides can change profile/effort/fallback/progress/timeout/recovery only; they
cannot change effects, authorization, completion or the business objective. Deleting overrides falls back to generic
quality resolution.

`wb-model` is ephemeral and currently accepts only `readonly`, `local_write` and `repo_write`. Durable requirements,
required context isolation, remote writes and irreversible effects fail before provider dispatch.

## Fallback behavior

```text
native Agent available + isolation preferred -> optional wb-subagent
headless + ephemeral model call             -> optional wb-model
durable requirement                         -> Session / Workflow
extension unavailable + no hard requirement -> current Agent direct execution
```

Effects are declarations, not authorization. Existing interaction mode, execution grant, owner machine gate and
readback contracts continue to control real writes regardless of execution path.

## Callers

- `apps.agent.agent_task` renders self-contained native/headless requests and audits callsites.
- `apps.agent.model_dispatch` consumes only `ModelExecutionRequest/v1`; it does not load a business Stage registry.
- `apps.agent.learning`, Lark report workflows and `.bin/commit` build requests through `agent_task`.
- `workbench/wb-repo/scripts/*` implement the same request/digest/fallback protocol without Workbench imports, preserving
  standalone copyability.
- `apps.agent.skill_execution` is Workbench Host policy. It may read owner-local Stage hints and choose direct versus
  headless execution; it is not a Public Skill dependency or a central Stage registry.

## Gates

```bash
.bin/agent_python -m apps.agent.portable_stages validate
.bin/agent_python -m apps.agent.skill_control_plane check-generated
.bin/agent_python -m apps.agent.agent_task audit --json
.bin/agent_python -m unittest apps.agent.tests.test_portable_stages
PYTHONPATH='' python3 -m unittest discover -s workbench/wb-repo/tests -p 'test_*.py'
```

The extension-free test copies each Stage-owning Public Skill without `wb-subagent`, `wb-model` or `sn-cli` and
validates that its contract remains complete. Extension tests use arbitrary business identities and verify generic
quality resolution, source blindness/bounded overrides, digest enforcement, effects rejection and direct fallback.
