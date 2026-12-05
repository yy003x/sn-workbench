# Portable Learning Candidate Contract

## Identity and merge

`candidate_id` is stable for the current candidate. The deterministic merge key is:

```text
topic_key + semantic_class + normalized scope + target.type
```

An exact-key upsert merges previously unseen evidence fingerprints and increments `revision`. A scope, semantic
class or target conflict creates a separate candidate or fails closed; it must not silently widen the candidate.
Cross-signal evidence retains the union of declared signals and revalidates every gate. An `in_training` candidate
is frozen against upsert; a new same-day candidate must not overwrite a resolved record's identity.

Candidates are current state, not an event archive. Historical trace belongs to optional outcome/resolution stores
and target owner receipts. Candidate content never embeds raw records.

## Proposal

The semantic synthesis contains exactly:

- `problem`: the bounded recurring need;
- `desired_behavior`: the observable behavior expected after training;
- `change_outline`: bounded implementation directions, not an exact mutation;
- `constraints`: invariants that must remain true;
- `exclusions`: what must not be learned or copied;
- `acceptance_cases`: positive, boundary, and regression objectives with explicit oracles;
- `recovery_expectations`: recovery properties that `sn-training` must preserve.

The synthesis Stage cannot alter evidence, gate checks, semantic class, scope or target. Unknown contract-changing
fields fail closed.

## Target owner

`target.type` is one of memory, rule, skill, code, config or knowledge. Owner identity is resolved later by the host
target registry; a candidate cannot authorize or select an implementation path by itself.

## Training handoff and cleanup

The candidate stops at `ready_for_training`. A later resolution binds candidate id, revision, digest, evidence
fingerprints, TrainingRun, owner receipt and finalize readback. Active candidate cleanup happens only after that
resolution is durable; if finalization fails after a target write, the candidate remains recoverable and the target
must not be applied again.
