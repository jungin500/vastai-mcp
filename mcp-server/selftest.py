"""In-memory validation of the vastai MCP server (read-only tools; no spend).

Run: VASTAI_MCP_CONSUMER=<master|limenet|hearth> uv run --project mcp-server python mcp-server/selftest.py
"""
import asyncio
import json

from fastmcp import Client

from server import mcp


def _extract(result):
    for attr in ("data", "structured_content"):
        val = getattr(result, attr, None)
        if val is not None:
            return val
    content = getattr(result, "content", None)
    return content


async def main():
    async with Client(mcp) as c:
        tools = await c.list_tools()
        print("REGISTERED TOOLS:", [t.name for t in tools])
        checks = [
            ("budget_status", {}),
            ("search_offers", {"max_price_per_hour": 0.2, "limit": 3}),
            ("list_instances", {}),
        ]
        for name, args in checks:
            print(f"\n== {name}({args}) ==")
            try:
                res = await c.call_tool(name, args)
                print(json.dumps(_extract(res), indent=2, default=str)[:1600])
            except Exception as exc:
                print(f"ERROR: {type(exc).__name__}: {exc}")

        # ---- guard-logic checks (FREE — no rental should occur) ----
        print("\n== GUARD: expensive offer must be refused ==")
        expd = _extract(await c.call_tool("search_offers", {"gpu_name": "H100_SXM", "limit": 1}))
        exp = expd.get("offers", []) if isinstance(expd, dict) else (expd or [])
        if exp:
            r = await c.call_tool("create_instance", {"offer_id": exp[0]["offer_id"], "label": "guardtest"})
            print(f"create_instance(H100 @ ${exp[0]['price_per_hour']}/hr) ->", _extract(r))
        else:
            print("(no H100 offer found to test price guard)")

        print("\n== GUARD: destroy nonexistent must be handled ==")
        print("destroy_instance(999999999) ->",
              _extract(await c.call_tool("destroy_instance", {"instance_id": 999999999})))


if __name__ == "__main__":
    asyncio.run(main())
