#!/usr/bin/env bash
# E2E: spawn a headless Haiku with ONLY the vastai MCP server, have it drive the
# full GPU rental lifecycle AND emit a "friction report". Captures the full
# stream-json transcript for analysis.
#
# Run from anywhere: bash e2e/run_e2e.sh
set -u
R=/ABS/PATH/vastai-mcp
WORK="$R/e2e/sandbox"          # the "empty directory" the agent runs in
rm -rf "$WORK"; mkdir -p "$WORK"
cp "$R/e2e/mcp.json" "$WORK/.mcp.json"
TASK="$(cat "$R/e2e/TASK.md")"

cd "$WORK"
claude -p "$TASK" \
  --model claude-haiku-4-5-20251001 \
  --mcp-config "$WORK/.mcp.json" \
  --strict-mcp-config \
  --permission-mode bypassPermissions \
  --disallowedTools Bash Edit Write NotebookEdit WebFetch WebSearch \
  --output-format stream-json --verbose \
  > "$R/e2e/transcript.jsonl" 2> "$R/e2e/stderr.log"
echo "claude exit=$?  transcript_lines=$(wc -l < "$R/e2e/transcript.jsonl")"
