# Portable Usage Review Loop

This compatibility entry preserves the review boundary while removing assumptions about a particular repository or
runtime.

1. Receive an explicit evidence source adapter, review window and inventory budget.
2. Extract only redacted metadata, stable references, fingerprints, independence keys and claims.
3. Mark stale, superseded or unlocatable evidence `current=false`.
4. Apply the signal-specific maturity and independence gates in
   [`evidence-and-promotion.md`](evidence-and-promotion.md).
5. Return a non-persistent ReviewResult for failed gates; never manufacture a candidate to fill a quota.
6. For passed gates, allow `review_synthesis` to produce only the six proposal fields.
7. Wrap the result in [`../schemas/learning-candidate.schema.json`](../schemas/learning-candidate.schema.json)
   and run the Skill-local validator before any candidate store adapter.
8. Keep evidence gate, authorization, owner apply, validation, readback and resolution as separate states.

Scheduled execution does not create authorization. It may maintain a pending candidate only when the caller already
authorized that store effect; persistent target promotion remains bounded by the explicit authorization and target
owner contract.
