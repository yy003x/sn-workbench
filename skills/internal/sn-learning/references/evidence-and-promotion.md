# Evidence Maturity and Candidate Gates

## Evidence maturity

| Maturity | Required provenance | What it can prove |
| --- | --- | --- |
| `observed` | one bounded observation | trend only; never persists a candidate alone |
| `corroborated` | an independently repeatable observation or cross-source agreement | repeated friction, method or routing pattern when at least two independent items exist |
| `validated` | current validator, artifact or readback reference | externally checked success or failure-prevention fact |
| `user_confirmed` | explicit user statement scoped to the proposed learning | preference or deliberate learning request, not technical validation by itself |

Maturity is categorical provenance, not a confidence score. `user_confirmed` does not automatically outrank a
technical validator, and `validated` does not imply user authorization. Each signal selects the relevant category.

## Deterministic signal gates

| Signal | Minimum current independent evidence | Required maturity |
| --- | ---: | --- |
| `repeated_friction` | 2 | `corroborated` |
| `validated_success` | 2 | `validated` |
| `stable_method` | 2 | `corroborated` |
| `stable_preference` | 1 | `user_confirmed` |
| `explicit_request` | 1 | `user_confirmed` |
| `routing_mismatch` | 2 | `corroborated` |

Independence is determined by distinct `independence_key` values, not by counting duplicate files or retries.
Superseded, stale or unlocatable evidence uses `current=false` and cannot satisfy a gate. For a multi-signal
candidate, every signal receives a separate gate check and its own evidence allowlist.

## Evidence and authorization are different

Passing an evidence gate permits a current candidate to exist. It never permits a persistent target mutation.
Authorization, preview binding and target execution belong to `sn-training` and the target owner. A model, router,
scheduler, candidate store or high score cannot issue that grant.

## Candidate completion

Candidate creation completes at `ready_for_training`. Later states may be written only from an exact TrainingRun
handoff and a durable resolution. `sn-learning` never marks a target as applied from file existence, a command exit,
or a generic manager status.
