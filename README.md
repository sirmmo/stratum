# Stratum

**Layer, not engine.** Make existing systems usable by AI agents, without migrations.

Stratum is a way of building, not a product. You do not replace what a company already runs: you put an open layer on top of it that answers two questions for any agent, and connects both to the outside world.

| Question | Answered by | Exposed over MCP as |
|---|---|---|
| **Who are you?** | an **ontology**: the entities, how they relate | resources (and a `describe_domain` tool) |
| **What can you do?** | **affordances**: the actions each entity offers *in its current state* | tools, one per API operation |
| How do the two meet the world? | the **MCP layer** in between | resources, prompts, tools |

This repository is a working example you can run in one command.

## The five principles

1. **Layer, not engine.** Work on top of what exists: legacy systems, vendor APIs, hardware from different makers. No big-bang migration.
2. **Depend on abstractions, not on vendors.** Every component talks to interfaces, never to a specific product. Swap a vendor without rewriting anything above it.
3. **Services declare what they can do.** Capabilities are declared, not wired by hand: a new service is discovered, not registered.
4. **Meaning lives in an ontology.** Data becomes legible to agents through explicit schemas, not through prompt engineering.
5. **Open by default.** Open code, open standards, integrability. The value is in know-how and in running it, not in lock-in.

## What you get

```
  any OpenAI client          any MCP client (Claude Desktop, Cursor, ...)
         |                              |
   aiproxy :8080  ------ MCP ------>  stratum-mcp :8765
   (agent loop)                      ontology  -> who are you?   (resources)
                                     OpenAPI   -> what can you do? (tools)
                                     prompt    -> operating brief
                                            |
                                      gateway :8000   discovers services from Docker labels,
                                            |         merges their OpenAPI, hides what is private
                                      fleet-sim :8100  the "existing system"
```

- **fleet-sim**: a fictional shared-mobility fleet in Florence. 300 vehicles, three hardware vendors, three incompatible legacy feeds (flat JSON, semicolon text, nested JSON). Each vehicle sends 2 to 100 telemetry points per minute. All data is synthetic.
- **[openapi-gateway](https://github.com/sirmmo/openapi-gateway)**: the fleet declares itself with Docker labels; the gateway finds it, publishes one normalized API and keeps the raw vendor feeds private.
- **stratum-mcp**: reads the gateway's OpenAPI and the ontology (`ontology/fleet.ttl`) and serves them over MCP. It knows nothing about fleets: point it at another gateway and another ontology and it operates another system.
- **[aiproxy](https://github.com/sirmmo/aiproxy)**: an OpenAI-compatible endpoint. Any app that speaks OpenAI now has a model that can read and operate the fleet.

## Quick start

```bash
cp .env.example .env        # add ANTHROPIC_API_KEY or OPENAI_API_KEY (optional for the smoke test)
docker compose up -d --build
./scripts/demo.sh
```

Or ask directly:

```bash
curl -s localhost:8080/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "fleet-ops",
  "messages": [{"role": "user", "content":
    "In Oltrarno, find the e-moped with the most battery that can open its helmet box, open it, and tell me what you did."}]
}'
```

No API key? `"model": "fleet-smoke"` runs one real tool call through the whole stack with no LLM involved (it answers "Yes."; the call shows in `docker compose logs aiproxy`).

To use the fleet from Claude Desktop or any MCP client, connect to `http://localhost:8765/mcp`.

## Affordances: state decides, not type

A vehicle's type says what it *could* do. Its state says what it *can* do now:

```json
{"id": "RUO-00005", "vendor": "ruota", "status": "available", "battery_pct": 92.6,
 "affordances": ["unlock", "ring", "open_trunk"]}
```

Ask for something it does not afford and the system says no, and says why:

```
HTTP 409 {"error": "KIN-00004 does not afford 'open_trunk' right now",
          "status": "available", "affordances": ["unlock"]}
```

The agent does not need to be told the business rules. It reads them.

## Make it yours

1. Replace `fleet-sim` with your services. Add the `gateway.stratum.*` labels, or list external services in `config/services.json`.
2. Describe your domain in `ontology/*.ttl`: classes, relations, affordances with `stratum:requires` and `stratum:exposedBy`.
3. Adjust the assistants in `aiproxy/config.yaml`.

Nothing in `stratum-mcp` changes.

## Why this exists

The pattern comes from production. On a hardware-agnostic vehicle-sharing platform (250,000 registered users, 15,000 vehicles online in parallel, each sending 2 to 100 datapoints a minute) the hard part was never a single integration: it was keeping the layer above the vendors stable while the vendors changed. Stratum is that layer, made readable by agents.

## Need this on your systems?

The **Agent-readiness audit** maps your systems, scores how usable they are by AI agents, and ships a working MCP prototype on one of them, in two weeks at a fixed price.

Marco Montanari · [ingmmo.com/stratum](https://ingmmo.com/stratum)
