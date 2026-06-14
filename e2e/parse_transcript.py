"""Render a Claude Code stream-json transcript into a readable trace.

Usage: python3 e2e/parse_transcript.py e2e/transcript.jsonl
Shows Haiku's text (complaints), each MCP tool call + args, truncated results,
and the final result text (the friction report).
"""
import json
import sys

path = sys.argv[1] if len(sys.argv) > 1 else "e2e/transcript.jsonl"


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return str(content)


for line in open(path):
    line = line.strip()
    if not line:
        continue
    try:
        ev = json.loads(line)
    except Exception:
        continue
    t = ev.get("type")
    if t == "assistant":
        for b in ev.get("message", {}).get("content", []):
            if b.get("type") == "text" and b.get("text", "").strip():
                print("\n[HAIKU] " + b["text"].strip())
            elif b.get("type") == "tool_use":
                print(f"\n[CALL] {b.get('name')}  {json.dumps(b.get('input', {}))[:220]}")
    elif t == "user":
        for b in ev.get("message", {}).get("content", []):
            if isinstance(b, dict) and b.get("type") == "tool_result":
                print(f"   -> {text_of(b.get('content', ''))[:280]}")
    elif t == "result":
        print("\n==================== FINAL RESULT ====================")
        print(text_of(ev.get("result", ""))[:6000])
