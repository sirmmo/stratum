#!/usr/bin/env bash
# Walks through the four layers of the kit. Run after `docker compose up -d`.
set -euo pipefail
ask() { curl -s localhost:8080/v1/chat/completions -H 'Content-Type: application/json' \
  -d "{\"model\":\"$1\",\"messages\":[{\"role\":\"user\",\"content\":\"$2\"}]}" \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["choices"][0]["message"]["content"])'; }

echo "== 1. The existing system speaks three dialects"
for v in voltaride kinetik ruota; do echo "-- $v"; curl -s "localhost:8100/legacy/$v/feed?limit=1"; echo; done

echo; echo "== 2. The gateway found it by itself and exposes one vocabulary (legacy feeds hidden)"
curl -s localhost:8000/openapi.json | python3 -c 'import sys,json; print("\n".join(json.load(sys.stdin)["paths"]))'

echo; echo "== 3. Smoke test through the whole stack (no API key needed)"
ask fleet-smoke "How is the fleet doing?"
echo "(aiproxy logs show the tool call: docker compose logs aiproxy | grep 'tool call')"

if [ -n "${ANTHROPIC_API_KEY:-}${OPENAI_API_KEY:-}" ]; then
  echo; echo "== 4. An agent that knows who the fleet is and what it can do"
  ask fleet-ops "In Oltrarno, find the e-moped with the most battery that can open its helmet box, open it, and tell me what you did."
else
  echo; echo "== 4. Set ANTHROPIC_API_KEY or OPENAI_API_KEY in .env to talk to the fleet-ops agent"
fi
