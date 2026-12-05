# Learning Result Contract

This compatibility entry now routes to the portable contracts:

- Candidate identity, proposal, training handoff and cleanup:
  [`candidate-contract.md`](candidate-contract.md).
- Evidence maturity and deterministic signal gates:
  [`evidence-and-promotion.md`](evidence-and-promotion.md).
- Machine contract: [`../schemas/learning-candidate.schema.json`](../schemas/learning-candidate.schema.json).

A review that does not pass every signal gate returns a non-persistent ReviewResult. A valid candidate ends at
`ready_for_training`; authorization, owner execution and final resolution are deliberately absent from this result.
