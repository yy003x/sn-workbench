# sn-subagent portable contract

## Owner boundary

| Fact | Owner |
| --- | --- |
| Stage business semantics, prompt, effects, completion and retry | Calling Public Skill |
| Self-contained request and semantic digest | Calling Public Skill |
| Host detection, quality mapping and native arguments | `sn-subagent` |
| Authorization and actual native launch | Current Agent Host |
| Result validation and business completion | Calling Public Skill |

## Source-blind resolution

`source.skill` and `source.stage` are identity fields for labels, metrics and receipts. Resolution must be invariant when
only source changes. `sn-subagent` may not load a Stage registry, call `resolve_stage`, or branch on a known business ID.

## Requirements and fallback

Hints are advisory. `isolation=preferred` allows direct main-Agent execution when the extension is unavailable.
Mandatory isolation or durability belongs to `execution_requirements`; unsupported requirements fail before launch.
Configured-model fallback is only valid before a native instance starts. A launched semantic task is never replayed in
the main Agent after failure or invalid output.

Host capability is explicit. Codex and Claude policies may expose native launch tools. A host such as Grok that has no
declared native subagent surface returns `status=fallback` with `action=execute_in_current_host` for advisory isolation,
or `status=unavailable` with `action=fail_closed` for a mandatory isolation or durability requirement. The adapter never
invents a tool name or silently treats a main-Agent execution as a native subagent launch.

## Digest

`content_digest` is canonical SHA-256 over `prompt`, `delegation`, `execution_hints`, optional
`execution_requirements`, `effects`, and `completion`. Identity-only `source` and `instance_id` are excluded.

## Receipt

`SubagentLaunchReceipt/v2` records `launched|blocked|failed_before_start`, source identity, host/tool, executor,
request/launch digests and model resolution. It is ephemeral unless the calling owner explicitly includes the minimal
receipt fields in its own audit record.
