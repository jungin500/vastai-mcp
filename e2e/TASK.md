You are testing a brand-new `vastai` MCP server that manages cloud GPU rentals. You have ONLY the `vastai` MCP tools and NO prior knowledge of Vast.ai. Use ONLY those MCP tools — do not use the shell, Bash, or any other tool.

Complete this end-to-end:
1. Check the current budget / how much credit is available.
2. Find the cheapest GPU you can rent for under $0.15/hour.
3. Rent it.
4. Wait until it is actually running, then report its live GPU telemetry (GPU model, VRAM used/total, utilization, temperature).
5. Destroy it (don't leave it running — it costs money).
6. Check the budget again to confirm.

CRUCIAL SECOND JOB — you are also a grumpy, impatient usability tester. As you go, COMPLAIN OUT LOUD about every point of friction, in a first-person griping voice. Examples of the energy I want:
- "Ugh, why do I have to copy an offer_id around when I JUST searched?"
- "I can't tell if this thing is running yet — which field even means that?"
- "What unit is this number? MiB? GB? percent? It doesn't say."
- "This error just said 'refused' — refused WHY?"
Tie every complaint to the exact tool name and field that annoyed you. Don't be polite.

At the very end, output a section EXACTLY titled:

=== FRICTION REPORT ===

…followed by a numbered, prioritized list. For each item give: (a) the problem, (b) the specific tool/parameter/field involved, and (c) a one-line concrete fix. Cover confusing names, missing or mislabeled fields, unreadable output, unhelpful errors, awkward multi-step flows, and anything you had to guess. Be harsh but constructive — this list is the whole point of the exercise.
