"""Controller happy-path smoke test of the PAID lifecycle through the MCP (in-memory).

Creates the cheapest guarded instance, waits for running, reads telemetry, then
ALWAYS destroys (finally:). A deadman switch should be armed externally as backstop.

Run: VASTAI_MCP_CONSUMER=<master|limenet|hearth> uv run --project mcp-server python mcp-server/smoke_lifecycle.py
"""
import asyncio
import json

from fastmcp import Client

from server import mcp


def _x(r):
    for a in ("data", "structured_content"):
        v = getattr(r, a, None)
        if v is not None:
            return v
    return getattr(r, "content", None)


async def main():
    async with Client(mcp) as c:
        print("BUDGET BEFORE:", json.dumps(_x(await c.call_tool("budget_status", {}))))
        res = _x(await c.call_tool("search_offers",
                                   {"region": "KR", "max_price_per_hour": 0.12, "limit": 3}))
        offers = res.get("offers", []) if isinstance(res, dict) else (res or [])
        print("OFFERS:", json.dumps(offers))
        if not offers:
            print("NO OFFERS — abort")
            return
        oid = offers[0]["offer_id"]
        cr = _x(await c.call_tool("create_instance", {"offer_id": oid, "label": "smoke", "disk_gb": 10}))
        print("CREATE:", json.dumps(cr))
        iid = cr.get("instance_id")
        if not iid:
            print("NO INSTANCE (refused?) — abort")
            return
        try:
            print("WAIT:", json.dumps(_x(await c.call_tool(
                "wait_for_running", {"instance_id": iid, "timeout_seconds": 240}))))
            print("DETAILS:", json.dumps(_x(await c.call_tool("instance_details", {"instance_id": iid}))))
            print("GPU_TELEMETRY:", json.dumps(_x(await c.call_tool("gpu_telemetry", {"instance_id": iid}))))
            print("RUN_REMOTE:", json.dumps(_x(await c.call_tool(
                "run_remote", {"instance_id": iid, "command": "free -m | head -2"}))))
        finally:
            print("DESTROY:", json.dumps(_x(await c.call_tool("destroy_instance", {"instance_id": iid}))))
        print("BUDGET AFTER:", json.dumps(_x(await c.call_tool("budget_status", {}))))


if __name__ == "__main__":
    asyncio.run(main())
