"""stratum-mcp: the layer that connects identity and capability to the outside world.

    ontology    -> "who are you?"     served as an MCP *resource* (and a tool, for
                                       clients that only use tools)
    affordances -> "what can you do?" every operation in the gateway's merged
                                       OpenAPI spec becomes an MCP *tool*
    MCP         -> the bridge, which also offers a *prompt* that puts the two
                   together for an agent

Nothing here knows about fleets. Point it at another gateway and another
ontology and it describes and operates another system.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import time
from typing import Any

import httpx
import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from rdflib import Graph, Namespace, RDF, RDFS, OWL
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

GATEWAY_URL = os.getenv("GATEWAY_URL", "http://gateway:8000").rstrip("/")
SPEC_PATH = os.getenv("GATEWAY_SPEC_PATH", "/openapi.json")
ONTOLOGY_PATH = os.getenv("ONTOLOGY_PATH", "/ontology/fleet.ttl")
SPEC_TTL = float(os.getenv("SPEC_TTL_SECONDS", "15"))
MAX_RESULT_CHARS = int(os.getenv("MAX_RESULT_CHARS", "20000"))
SERVER_NAME = os.getenv("STRATUM_NAME", "stratum")

STRATUM = Namespace("https://ingmmo.com/stratum/ns#")
log = logging.getLogger("stratum-mcp")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

_HTTP = {"get", "post", "put", "patch", "delete"}


# ------------------------------------------------------------------ who are you? (ontology)

def _label(g: Graph, node) -> str:
    return str(g.value(node, RDFS.label) or node.split("#")[-1].split("/")[-1])


def describe_ontology(path: str = ONTOLOGY_PATH) -> str:
    g = Graph()
    g.parse(path, format="turtle")

    def ops(node) -> str:
        found = sorted(str(o) for o in g.objects(node, STRATUM.exposedBy))
        return f" (tools: {', '.join(found)})" if found else ""

    core = str(STRATUM)
    classes = [c for c in g.subjects(RDF.type, OWL.Class) if not str(c).startswith(core)]
    affordances = list(g.subjects(RDF.type, STRATUM.Affordance))
    props = [p for t in (OWL.ObjectProperty, OWL.DatatypeProperty)
             for p in g.subjects(RDF.type, t) if not str(p).startswith(core)]

    lines = ["# Who I am", ""]
    for c in sorted(classes, key=lambda n: _label(g, n)):
        lines.append(f"- **{_label(g, c)}**: {g.value(c, RDFS.comment) or ''}{ops(c)}")
        instances = sorted(g.subjects(RDF.type, c), key=lambda n: _label(g, n))
        for i in instances:
            extra = sorted(_label(g, o) for p, o in g.predicate_objects(i)
                           if (o, RDF.type, STRATUM.Affordance) in g)
            sup = f" Can: {', '.join(extra)}." if extra else ""
            lines.append(f"  - {_label(g, i)}: {g.value(i, RDFS.comment) or ''}{sup}")

    if props:
        lines += ["", "## Relations"]
        for p in sorted(props, key=lambda n: _label(g, n)):
            d, r = g.value(p, RDFS.domain), g.value(p, RDFS.range)
            arrow = f" ({_label(g, d)} -> {_label(g, r)})" if d is not None and r is not None else ""
            note = f": {g.value(p, RDFS.comment)}" if g.value(p, RDFS.comment) else ""
            lines.append(f"- {_label(g, p)}{arrow}{note}")

    if affordances:
        lines += ["", "# What I can do", ""]
        for a in sorted(affordances, key=lambda n: _label(g, n)):
            req = g.value(a, STRATUM.requires)
            lines.append(f"- **{_label(g, a)}**: {g.value(a, RDFS.comment) or ''}"
                         f"{' Requires: ' + str(req) + '.' if req else ''}{ops(a)}")
        lines += ["", "Always check an entity's current affordances before acting: "
                      "the state decides what is possible, not the type alone."]
    return "\n".join(lines)


# ------------------------------------------------------------------ what can you do? (OpenAPI -> tools)

class SpecCache:
    def __init__(self):
        self.spec: dict | None = None
        self.at = 0.0
        self.ops: dict[str, dict] = {}

    async def get(self) -> dict[str, dict]:
        if self.spec is not None and time.time() - self.at < SPEC_TTL:
            return self.ops
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                r = await c.get(GATEWAY_URL + SPEC_PATH)
                r.raise_for_status()
                self.spec = r.json()
                self.ops = _operations(self.spec)
                self.at = time.time()
        except Exception as e:  # gateway not up yet: keep what we had
            log.warning("cannot fetch %s%s: %s", GATEWAY_URL, SPEC_PATH, e)
        return self.ops


def _resolve(node: Any, spec: dict, depth: int = 0) -> Any:
    if depth > 12:
        return {}
    if isinstance(node, dict):
        if "$ref" in node and isinstance(node["$ref"], str) and node["$ref"].startswith("#/"):
            target: Any = spec
            for part in node["$ref"][2:].split("/"):
                target = target.get(part, {}) if isinstance(target, dict) else {}
            return _resolve(target, spec, depth + 1)
        return {k: _resolve(v, spec, depth + 1) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve(v, spec, depth + 1) for v in node]
    return node


def _tool_name(op: dict, method: str, path: str) -> str:
    raw = op.get("operationId") or f"{method}_{path}"
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", raw).strip("_")[:64]


def _operations(spec: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for path, item in spec.get("paths", {}).items():
        shared = item.get("parameters", [])
        for method, op in item.items():
            if method not in _HTTP:
                continue
            params = [_resolve(p, spec) for p in shared + op.get("parameters", [])]
            props: dict[str, Any] = {}
            required: list[str] = []
            for p in params:
                if p.get("in") not in ("path", "query"):
                    continue
                schema = dict(p.get("schema", {}))
                schema.pop("title", None)
                if p.get("description"):
                    schema["description"] = p["description"]
                props[p["name"]] = schema
                if p.get("required"):
                    required.append(p["name"])
            body = op.get("requestBody")
            if body:
                schema = _resolve(body.get("content", {}).get("application/json", {}).get("schema", {}), spec)
                if schema:
                    props["body"] = schema
                    if body.get("required"):
                        required.append("body")
            name = _tool_name(op, method, path)
            desc = " ".join(x for x in (op.get("summary"), op.get("description")) if x)
            out[name] = {
                "method": method.upper(), "path": path, "params": params,
                "tool": types.Tool(
                    name=name,
                    description=f"{desc}\n[{method.upper()} {path}]".strip(),
                    inputSchema={"type": "object", "properties": props, "required": required},
                ),
            }
    return out


async def _invoke(op: dict, args: dict) -> str:
    path, query = op["path"], {}
    for p in op["params"]:
        name = p.get("name")
        if name not in args or args[name] is None:
            continue
        if p.get("in") == "path":
            path = path.replace("{" + name + "}", str(args[name]))
        elif p.get("in") == "query":
            query[name] = args[name]
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.request(op["method"], GATEWAY_URL + path, params=query, json=args.get("body"))
    text = r.text if len(r.text) <= MAX_RESULT_CHARS else r.text[:MAX_RESULT_CHARS] + "\n[truncated]"
    return text if r.is_success else f"HTTP {r.status_code}\n{text}"


# ------------------------------------------------------------------ MCP server

server = Server(SERVER_NAME)
cache = SpecCache()

DESCRIBE = types.Tool(
    name="describe_domain",
    description="Who is this system: the entities it is made of, how they relate, and which "
                "actions (affordances) they offer under which conditions. Call this first.",
    inputSchema={"type": "object", "properties": {}, "required": []},
)


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    ops = await cache.get()
    return [DESCRIBE] + [o["tool"] for o in ops.values()]


@server.call_tool()
async def call_tool(name: str, arguments: dict | None) -> list[types.TextContent]:
    if name == DESCRIBE.name:
        return [types.TextContent(type="text", text=describe_ontology())]
    ops = await cache.get()
    if name not in ops:
        raise ValueError(f"Unknown tool {name}")
    return [types.TextContent(type="text", text=await _invoke(ops[name], arguments or {}))]


@server.list_resources()
async def list_resources() -> list[types.Resource]:
    return [
        types.Resource(uri="stratum://identity", name="identity", mimeType="text/markdown",
                       description="Who this system is and what it can do (from the ontology)."),
        types.Resource(uri="stratum://ontology", name="ontology", mimeType="text/turtle",
                       description="The raw ontology (Turtle)."),
    ]


@server.read_resource()
async def read_resource(uri) -> str:
    if str(uri) == "stratum://identity":
        return describe_ontology()
    if str(uri) == "stratum://ontology":
        with open(ONTOLOGY_PATH, encoding="utf-8") as f:
            return f.read()
    raise ValueError(f"Unknown resource {uri}")


OPERATE = types.Prompt(
    name="operate",
    description="Brief an agent on this system, then pursue a goal using its tools.",
    arguments=[types.PromptArgument(name="goal", description="What you want done", required=True)],
)


@server.list_prompts()
async def list_prompts() -> list[types.Prompt]:
    return [OPERATE]


@server.get_prompt()
async def get_prompt(name: str, arguments: dict | None) -> types.GetPromptResult:
    if name != OPERATE.name:
        raise ValueError(f"Unknown prompt {name}")
    goal = (arguments or {}).get("goal", "Give me an overview of the system.")
    text = (f"{describe_ontology()}\n\n---\n"
            "You operate this system through its tools. Read state before acting, act only on "
            "affordances the entity offers right now, and report what you did with ids.\n\n"
            f"Goal: {goal}")
    return types.GetPromptResult(
        description="Stratum operating brief",
        messages=[types.PromptMessage(role="user", content=types.TextContent(type="text", text=text))],
    )


session_manager = StreamableHTTPSessionManager(app=server, stateless=True)


async def _mcp(scope, receive, send):
    await session_manager.handle_request(scope, receive, send)


async def _health(_request):
    ops = await cache.get()
    return JSONResponse({"ok": True, "gateway": GATEWAY_URL, "tools": 1 + len(ops)})


@contextlib.asynccontextmanager
async def lifespan(_app):
    async with session_manager.run():
        yield


app = Starlette(routes=[Route("/health", _health), Mount("/", app=_mcp)], lifespan=lifespan)
