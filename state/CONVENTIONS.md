# Shared-state conventions (single source of truth)

To prevent subagents from confusing each other's instances ("I made 1 VM but see 2"):

- **Only the controller (main agent) creates/destroys paid instances.** All subagents are STRICTLY READ-ONLY.
- Every experiment instance is created with a label prefixed `vastdoc-`.
- `state/ledger.jsonl` is the append-only single source of truth. One JSON object per line:
  `{"ts": <unix>, "event": "create|destroy|note", "instance_id": <id>, "offer_id": <id>, "gpu": "...", "dph_total": <float>, "label": "vastdoc-...", "note": "..."}`
- **Budget:** hard cap **< $5.00** total; minimize. Account is credit-only (~$10.34) and cannot overspend credit.
- **Deadman switch:** a background timer force-destroys all `vastdoc-` instances after ~25 min as a safety net (logs to `state/deadman.log`). Re-armed per paid session.
- **Verification discipline:** tag each documented fact `verified-empirical`, `from-help`, `from-docs`, or `unverified`.
