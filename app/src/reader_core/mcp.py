"""The Model Context Protocol (MCP) for agents: one JSON message in, one out, and nothing kept in between.

Written by hand because the official package brings along far more than a Worker should load for this. It speaks the
version of 2026-07-28, where every request stands alone, and the two before it, which open with ``initialize``.
Spec: https://modelcontextprotocol.io/specification/2026-07-28
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping

from pydantic import ValidationError

from .agent_tools import INSTRUCTIONS, TOOLS, Reader, ToolError
from .safe_json import read_json
from .web_app import APP_NAME

MODERN = "2026-07-28"
OLDER = ("2025-11-25", "2025-06-18")  # newest first
SERVER = {"name": "actually-good-internet", "title": APP_NAME, "version": "1.0.0"}
_META = "io.modelcontextprotocol/"
_LIST_LASTS_MS = 300_000

PARSE_ERROR, INVALID_REQUEST, NO_SUCH_METHOD, INVALID_PARAMS = -32700, -32600, -32601, -32602
HEADER_MISMATCH, UNSUPPORTED_VERSION = -32020, -32022

Answer = tuple[int, dict | None]  # HTTP status and JSON body


class _Refused(Exception):
    def __init__(self, status: int, code: int, message: str, data: dict | None = None):
        self.status, self.error = status, {"code": code, "message": message, **({"data": data} if data else {})}


async def answer(body: bytes, headers: Mapping[str, str], reader: Reader) -> Answer:
    """``headers`` must find names in any case, as Starlette's do."""
    request_id = None
    try:
        try:
            message = read_json(body.decode())
        except ValueError:
            raise _Refused(400, PARSE_ERROR, "Not JSON") from None
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            raise _Refused(400, INVALID_REQUEST, "Not a single JSON-RPC request")
        if "id" not in message:  # a notification, such as "initialized". None of them matter here
            return 202, None
        if type(message["id"]) not in (str, int):
            raise _Refused(400, INVALID_REQUEST, "The id must be a string or a whole number")
        request_id = message["id"]
        params = message.get("params", {})
        if not isinstance(params, dict):
            raise _Refused(400, INVALID_PARAMS, "params must be an object")
        modern = _is_modern(message["method"], params, headers)
        result = await _result(message["method"], params, modern, reader)
        if modern:
            result = {"resultType": "complete", **result, "_meta": {_META + "serverInfo": SERVER}}
        return 200, {"jsonrpc": "2.0", "id": request_id, "result": result}
    except _Refused as no:
        return no.status, {"jsonrpc": "2.0", "id": request_id, "error": no.error}


def _is_modern(method: str, params: dict, headers: Mapping[str, str]) -> bool:
    """Whether the request is in the current version. Refuses versions we don't speak, and headers that say something else than the body."""
    if method == "initialize":  # only the older versions have it, and it settles the version itself
        return False
    meta = params.get("_meta")
    in_body = meta.get(_META + "protocolVersion") if isinstance(meta, dict) else None
    in_header = headers.get("mcp-protocol-version")
    for version in (in_body, in_header):
        if version is not None and version not in (MODERN, *OLDER):
            raise _Refused(400, UNSUPPORTED_VERSION, "Unsupported protocol version", {"supported": [MODERN, *OLDER], "requested": str(version)})
    if MODERN not in (in_body, in_header):
        return False
    expected = {"MCP-Protocol-Version": (in_header, in_body), "Mcp-Method": (headers.get("mcp-method"), method)}
    if method == "tools/call":
        expected["Mcp-Name"] = (_decoded(headers.get("mcp-name")), params.get("name"))
    for name, (header, value) in expected.items():
        if header is None or header != value:
            raise _Refused(400, HEADER_MISMATCH, f"Header mismatch: {name} is missing or differs from the body")
    if not isinstance(meta.get(_META + "clientCapabilities"), dict):
        raise _Refused(400, INVALID_PARAMS, f"_meta needs {_META}clientCapabilities")
    return True


def _decoded(header: str | None) -> str | None:
    """A header value, which is in base64 if it couldn't be sent as it is."""
    if header and header.startswith("=?base64?") and header.endswith("?="):
        try:
            return base64.b64decode(header[9:-2], validate=True).decode()
        except ValueError:  # not base64, or not text
            return None
    return header


async def _result(method: str, params: dict, modern: bool, reader: Reader) -> dict:
    if method == "tools/call":
        return await _call(params, reader)
    if method == "tools/list":
        lasts = {"ttlMs": _LIST_LASTS_MS, "cacheScope": "private"} if modern else {}
        return {"tools": [t.described() for t in TOOLS.values()], **lasts}
    about = {"capabilities": {"tools": {}}, "instructions": INSTRUCTIONS}
    if modern and method == "server/discover":
        return {"supportedVersions": [MODERN], **about, "ttlMs": _LIST_LASTS_MS, "cacheScope": "private"}
    if not modern and method == "initialize":
        asked = params.get("protocolVersion")
        return {"protocolVersion": asked if asked in OLDER else OLDER[0], "serverInfo": SERVER, **about}
    if not modern and method == "ping":
        return {}
    raise _Refused(404 if modern else 200, NO_SUCH_METHOD, "Method not found")


async def _call(params: dict, reader: Reader) -> dict:
    name = params.get("name")
    tool = TOOLS.get(name) if isinstance(name, str) else None
    if tool is None:
        raise _Refused(200, INVALID_PARAMS, "Unknown tool")
    arguments = params.get("arguments")
    try:
        done = await tool.run(reader, tool.takes.model_validate({} if arguments is None else arguments))
    except ValidationError as exc:
        return _said("; ".join(f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()), failed=True)
    except ToolError as exc:
        return _said(str(exc), failed=True)
    return _said(json.dumps(done, ensure_ascii=False))


def _said(text: str, failed: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": failed}
