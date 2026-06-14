# E2E Friction Report — Haiku grumpy-tester (2026-06-13)

A headless **Haiku** agent was given *only* the `vastai` MCP tools (no SKILL.md) and told to drive the full GPU-rental lifecycle **and complain** about every DX annoyance. It completed everything successfully:

`budget_status → search_offers → create_instance (40797813) → wait_for_running (65s) → gpu_telemetry → destroy_instance → budget_status`, spending ~$0.0001, leaving 0 instances. SSH telemetry worked headless — confirming the authorized_keys fix.

## Findings & resolutions

| # | Complaint | Verdict | Resolution |
|---|-----------|---------|-----------|
| 1 | `search_offers` result is wrapped in an opaque `"result"` key | **Valid** (fastmcp wraps bare-list returns) | Return `{"offers": [...], "count": N}` — named, self-describing |
| 2 | `create_instance` silently prepends a label prefix | Already handled | Response already returns the final `label`; docstring already notes the prefix |
| 3 | VRAM only in MiB (`2 MiB / 8192 MiB`) — hard to read | **Valid** | Added `vram_used_gb` / `vram_total_gb` alongside MiB |
| 4 | `direct_ports` / `cuda` field names unclear | **Valid (minor)** | Renamed → `direct_port_count` / `cuda_version` |
| 5 | `budget_status.runway_hours: null` when idle forces null-handling | **Valid** | Added `runway_note` (`"unlimited — nothing is running"`) |
| 6 | No price visible right after create | Already handled | `create_instance` response already includes `price_per_hour` |

**Takeaway:** the complaining-weak-model technique surfaced 4 real output-clarity bugs that a stronger model would have silently worked around — and confirmed 2 design choices were already fine. All code fixes are output-formatting only (no lifecycle behavior change).

Raw transcript: `e2e/transcript.jsonl` · render with `python3 e2e/parse_transcript.py e2e/transcript.jsonl`.
