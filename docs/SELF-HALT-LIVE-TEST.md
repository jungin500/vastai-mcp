# Self-halt live test procedure (for JungIn — costs money, tier O)

> **Status (2026-11-06):** the 2026-11-05 Docker test found that the timer does NOT stop the container
> (`kill -9 1` is ignored by a container's PID 1); evidence:
> `/Users/jungin500/Projects/Agentic-Engineering/openspec/changes/open-items-gpu-window/evidence/stop-timer-docker-test.md`.
> A live Vast.ai test is therefore only of interest for an entrypoint-script PID 1 (a different mechanism).
> The procedure below is kept as written for that case; for the current onstart timer it is not needed.

**Goal:** prove the onstart timer `nohup bash -c 'sleep N; kill -9 1'` (server.py `_build_onstart`)
stops GPU billing on its own. Unverified so far (instance 58328656 was destroyed at 22 min, before
its 60-min timer).

**Cost:** one cheapest offer (≈0.10–0.20 $/h) for ≈10 min ≈ 0.03 $. Needs a free concurrency slot.

1. `budget_status` — note `credit_usd`, confirm `running_instances` is 0.
2. `search_offers(max_price_per_hour=0.2, limit=3)` — pick the cheapest `offer_id`.
3. `create_instance(offer_id=<id>, label="selfhalt-test", max_lifetime_minutes=5)` — note
   `instance_id` and the time (T0).
4. Poll `wait_for_running(instance_id)` until ready (note T1). Timer starts at onstart ≈ T1.
5. `run_remote(instance_id, "ps -ef | grep -c VASTAI_MCP_TTL_HALT")` — expect ≥1 (the timer is alive).
6. Wait until T1 + 6 min. Then `instance_details(instance_id)` and
   `HOME=/Users/jungin500 vastai show instance <id> --raw`:
   - **PASS:** `actual_status` is `exited`/`stopped`, `run_remote` fails, and the instance's billing
     line on the Vast.ai console shows only storage after T1+5 min.
   - **FAIL:** still `running` at T1 + 7 min.
7. **Always destroy afterwards** (an exited instance still bills storage):
   `destroy_instance(instance_id)`. Confirm `list_instances` is empty and `budget_status` burn is 0.
8. Record the result (T0, T1, halt time, status text, cost) in `CHANGELOG.md` Pending and
   `LESSONS_LEARNED.md`. If it FAILS, the timer is not a money safety; keep destroying by hand.

Note: Vast may restart a container whose PID 1 died (`intended_status=running`). If step 6 shows it
`running` again with a new `start_date`, that is a FAIL of the mechanism, not of the test.
