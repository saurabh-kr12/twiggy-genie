"""Real Streamable HTTP MCP client used by Genie to discover and invoke the 8 /mcp tools."""
import json
import time
from dataclasses import dataclass
from typing import Any

import httpx

MCP_PROTOCOL_VERSION = "2025-11-25"


@dataclass
class MCPToolResult:
    is_error: bool
    text: str
    structured: dict[str, Any] | None
    latency_ms: float


def _sanitize_schema_for_llm(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip keys ($schema, title on nested props, default=null noise) that trip strict OpenAI-compat validators."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in {"$schema", "additionalProperties"}:
            continue
        if k == "properties" and isinstance(v, dict):
            cleaned_props: dict[str, Any] = {}
            for prop_name, prop_def in v.items():
                if isinstance(prop_def, dict):
                    p = {pk: pv for pk, pv in prop_def.items() if pk not in {"title", "$schema"}}
                    # Flatten Pydantic's anyOf: [{type: X}, {type: "null"}] into simple {type: X}.
                    if "anyOf" in p and isinstance(p["anyOf"], list):
                        non_null = [item for item in p["anyOf"] if item.get("type") != "null"]
                        if len(non_null) == 1:
                            merged = {**p, **non_null[0]}
                            merged.pop("anyOf", None)
                            p = merged
                    cleaned_props[prop_name] = p
            out["properties"] = cleaned_props
        else:
            out[k] = v
    if "type" not in out:
        out["type"] = "object"
    if "properties" not in out:
        out["properties"] = {}
    return out


def mcp_tools_to_openai(mcp_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert MCP tools/list definitions into OpenAI Chat Completions tool specs."""
    specs: list[dict[str, Any]] = []
    for tool in mcp_tools:
        specs.append(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description") or tool.get("title") or tool["name"],
                    "parameters": _sanitize_schema_for_llm(tool.get("inputSchema") or {}),
                },
            }
        )
    return specs


class MCPHttpClient:
    """Calls the remote Streamable HTTP /mcp endpoint with the user's Bearer token."""

    def __init__(
        self,
        mcp_url: str,
        bearer_token: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 25.0,
    ) -> None:
        self.mcp_url = mcp_url
        self.bearer_token = bearer_token
        self.transport = transport
        self.timeout_seconds = timeout_seconds
        self._req_id = 0

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.bearer_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        }

    async def _rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._req_id += 1
        payload = {"jsonrpc": "2.0", "id": self._req_id, "method": method, "params": params}
        async with httpx.AsyncClient(
            transport=self.transport, timeout=self.timeout_seconds
        ) as client:
            resp = await client.post(self.mcp_url, headers=self._headers(), json=payload)
        if resp.status_code != 200:
            raise RuntimeError(f"MCP {method} failed with HTTP {resp.status_code}: {resp.text[:200]}")

        content_type = resp.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            # Parse first JSON-RPC data line from SSE stream if server ever responds in SSE mode.
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    body = json.loads(line[5:].strip())
                    if "result" in body or "error" in body:
                        return body
            raise RuntimeError(f"Empty SSE response from MCP {method}")
        return resp.json()

    async def list_tools(self) -> list[dict[str, Any]]:
        body = await self._rpc("tools/list", {})
        if "error" in body:
            raise RuntimeError(f"MCP tools/list error: {body['error']}")
        return body["result"]["tools"]

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> MCPToolResult:
        t0 = time.perf_counter()
        body = await self._rpc("tools/call", {"name": name, "arguments": arguments or {}})
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)

        if "error" in body:
            err = body["error"]
            return MCPToolResult(
                is_error=True,
                text=f"[mcp_rpc_error] {err.get('message', str(err))}",
                structured=None,
                latency_ms=latency_ms,
            )

        result = body["result"]
        text_parts = [p.get("text", "") for p in result.get("content", []) if p.get("type") == "text"]
        raw_text = "\n".join(text_parts)
        structured = result.get("structuredContent")
        if structured is None and raw_text and not result.get("isError"):
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, dict):
                    structured = parsed
            except json.JSONDecodeError:
                pass

        return MCPToolResult(
            is_error=bool(result.get("isError", False)),
            text=raw_text,
            structured=structured,
            latency_ms=latency_ms,
        )