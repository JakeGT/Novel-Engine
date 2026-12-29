"""The MCP endpoint: full stateful Streamable HTTP + SSE and stateless JSON-RPC (QRY-003, ADR-024, ADR-033).

Streamable HTTP at ``/mcp`` backed by the official ``mcp`` Python SDK types and Novel Engine's
durable PostgreSQL job runner. Speaks both eras of the Model Context Protocol on the same endpoint:

* **2026-07-28** (stateless or stateful): every request carries its protocol version in
  ``params._meta``; the ``MCP-Protocol-Version``, ``Mcp-Method`` and ``Mcp-Name``
  headers must match the body (400 ``HeaderMismatch`` otherwise); ``server/discover``.
* **2025-11-25, 2025-06-18 and 2025-03-26** (``initialize`` handshake): supports both
  stateless single-POST JSON-RPC and stateful SSE sessions (``Mcp-Session-Id``, ``GET /mcp``,
  ``DELETE /mcp``, live ``notifications/progress`` frames for durable background jobs).

Every single request — including every call inside an open session — is freshly authenticated
against ``AccessKeyService.authenticate`` (never cached), checked for browser ``Origin`` (DNS
rebinding), capped at 1 MB, and enforced against both the key's granted scopes and its holder's
live current role. Logs and use counts record only method/tool/resource/prompt and outcome,
never story prose or arguments.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from backend.api.mcp_common import scope_refusal_message
from backend.api.mcp_resources import (
    get_prompt,
    list_prompts,
    list_resource_templates,
    list_resources,
    read_resource,
)
from backend.api.mcp_server import (
    McpSessionStore,
    build_mcp_sdk_server,
    format_progress_notification,
    format_sse_frame,
)
from backend.api.mcp_tools import ALL_TOOLS, ToolCall, tools_for
from backend.core.logging import log_event
from backend.domain.errors import DomainError, RateLimitedError, UnauthorizedError
from backend.domain.journal import HeadConflict, MutationNotFound, RevisionConflict
from backend.domain.operations import OperationValidationError
from backend.domain.review import IllegalTransition
from backend.domain.validation import CanonValidationError
from backend.services.access_key_service import AccessKeyService, MachineCaller

logger = logging.getLogger("backend.api.mcp")

router = APIRouter()

MODERN_VERSIONS: tuple[str, ...] = ("2026-07-28",)
LEGACY_VERSIONS: tuple[str, ...] = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED_VERSIONS: tuple[str, ...] = (*MODERN_VERSIONS, *LEGACY_VERSIONS)
HEADERLESS_VERSION = "2025-03-26"

MAX_BODY_BYTES = 1_000_000
SERVER_NAME = "novel-engine"
META = "io.modelcontextprotocol/"

# JSON-RPC 2.0 and MCP error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
UNAUTHORIZED = -32001
RATE_LIMITED = -32002
HEADER_MISMATCH = -32020
UNSUPPORTED_VERSION = -32022

INSTRUCTIONS = (
    "Novel Engine keeps an author's story: its bible of people, places and things, facts and "
    "beliefs, plan, beat sheets, character voices, scenes, revision inbox, pacing, timeline, "
    "what-ifs, world research dossiers, beta reader runs, and visual drafts. Start with "
    "list_stories or read novel://stories. Tools available depend on this access key's granted "
    "scopes (read_only, suggest_canon, studio_write, research_and_jobs, manage_projects, and "
    "owner-only commit_canon). Long-running authoring, research, and audit jobs return a durable "
    "job_id immediately and stream notifications/progress over SSE when requested."
)


class _Refusal(Exception):
    """A request refused before any tool runs: an HTTP status and a JSON-RPC error."""

    def __init__(
        self,
        status: int,
        code: int,
        message: str,
        *,
        data: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.data = data
        self.headers = headers or {}


def _sessions(request: Request) -> McpSessionStore:
    container = request.app.state.container
    store: McpSessionStore | None = getattr(container, "mcp_sessions", None)
    if store is None:
        store = McpSessionStore()
        container.mcp_sessions = store
    return store


def _error(message_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": message_id, "error": error}


def _answer(status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> Response:
    return JSONResponse(status_code=status, content=body, headers=headers)


def _server_info(request: Request) -> dict[str, str]:
    settings = request.app.state.container.settings
    sdk_server = build_mcp_sdk_server(settings.PROJECT_VERSION)
    return {"name": sdk_server.name, "title": "Novel Engine", "version": settings.PROJECT_VERSION}


def _capabilities() -> dict[str, Any]:
    return {
        "tools": {"listChanged": False},
        "resources": {"subscribe": False, "listChanged": False},
        "prompts": {"listChanged": False},
    }


_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def _origin_allowed(request: Request) -> bool:
    """A browser's Origin must be this site's own; other clients send none."""
    origin = request.headers.get("origin")
    if origin is None:
        return True
    settings = request.app.state.container.settings
    if not settings.is_hosted:
        return (urlsplit(origin).hostname or "") in _LOOPBACK
    allowed = set()
    for configured in (settings.OIDC_REDIRECT_URI, settings.OIDC_POST_LOGOUT_REDIRECT_URI):
        if configured:
            parts = urlsplit(configured)
            allowed.add(f"{parts.scheme}://{parts.netloc}")
    return origin in allowed


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip() or None


def _decode_header(value: str) -> str:
    """Undo the Base64 sentinel form MCP uses for header values that are not plain ASCII."""
    if value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[len("=?base64?") : -2], validate=True).decode("utf-8")
        except ValueError:
            raise _Refusal(400, HEADER_MISMATCH, "A header is not valid Base64.") from None
    return value


def _check_modern_headers(request: Request, version: str, method: str, params: dict) -> None:
    header_version = request.headers.get("mcp-protocol-version")
    if header_version != version:
        raise _Refusal(
            400,
            HEADER_MISMATCH,
            "The MCP-Protocol-Version header must match the request's protocol version.",
        )
    if request.headers.get("mcp-method") != method:
        raise _Refusal(400, HEADER_MISMATCH, "The Mcp-Method header must match the method.")
    if method == "tools/call":
        named = request.headers.get("mcp-name")
        if named is None or _decode_header(named) != params.get("name"):
            raise _Refusal(400, HEADER_MISMATCH, "The Mcp-Name header must match the tool name.")


def _protocol(request: Request, method: str, params: dict) -> tuple[str, bool]:
    """The protocol version this request speaks, and whether it is the stateless era."""
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    stated = meta.get(f"{META}protocolVersion") if meta else None
    if isinstance(stated, str):
        if stated not in MODERN_VERSIONS:
            raise _Refusal(
                400,
                UNSUPPORTED_VERSION,
                "Unsupported protocol version",
                data={"supported": list(SUPPORTED_VERSIONS), "requested": stated},
            )
        _check_modern_headers(request, stated, method, params)
        return stated, True
    if method == "initialize":
        asked = params.get("protocolVersion")
        return (asked if asked in LEGACY_VERSIONS else LEGACY_VERSIONS[0]), False
    header_version = request.headers.get("mcp-protocol-version")
    if header_version is None:
        return HEADERLESS_VERSION, False
    if header_version not in LEGACY_VERSIONS:
        raise _Refusal(
            400,
            UNSUPPORTED_VERSION,
            "Unsupported protocol version",
            data={"supported": list(SUPPORTED_VERSIONS), "requested": header_version},
        )
    return header_version, False


async def _caller(request: Request) -> MachineCaller:
    service: AccessKeyService = request.app.state.container.access_key_service
    client = request.client.host if request.client else "unknown"
    try:
        return await service.authenticate(_bearer(request), client=client)
    except UnauthorizedError as error:
        raise _Refusal(
            401,
            UNAUTHORIZED,
            error.detail,
            headers={
                "WWW-Authenticate": 'Bearer realm="Novel Engine", error="invalid_token"',
            },
        ) from None
    except RateLimitedError as error:
        raise _Refusal(429, RATE_LIMITED, error.detail, headers={"Retry-After": "60"}) from None


def _tool_failure(error: Exception) -> str:
    """Plain words for why a tool could not do what it was asked."""
    if isinstance(error, DomainError):
        return error.detail
    if isinstance(error, MutationNotFound):
        return "That was not found."
    if isinstance(error, (HeadConflict, RevisionConflict)):
        return "The story changed meanwhile. Try again."
    if isinstance(error, (CanonValidationError, OperationValidationError, IllegalTransition)):
        return f"Those changes cannot be applied: {error}"
    raise error


async def _call_tool(
    request: Request,
    caller: MachineCaller,
    params: dict,
    *,
    progress_cb: Any = None,
) -> tuple[dict[str, Any], str, bool]:
    """Run one tool. Returns the result, the tool's name for counting, and whether refused."""
    name = params.get("name")
    tool = ALL_TOOLS.get(name) if isinstance(name, str) else None
    if tool is None:
        raise _Refusal(200, INVALID_PARAMS, f"There is no tool called {str(name)[:60]!r}.")
    raw = params.get("arguments") or {}
    if not isinstance(raw, dict):
        raise _Refusal(200, INVALID_PARAMS, "Tool arguments must be an object.")
    try:
        if tool not in tools_for(caller):
            raise _ToolRefused(scope_refusal_message(tool.scope))
        try:
            arguments: BaseModel = tool.arguments.model_validate(raw)
        except PydanticValidationError as error:
            first = error.errors()[0]
            where = ".".join(str(part) for part in first.get("loc", ())) or "arguments"
            raise _ToolRefused(f"The argument {where!r} is not right: {first['msg']}.") from None
        call = ToolCall(
            container=request.app.state.container,
            caller=caller,
            arguments=arguments,
            correlation_id=getattr(request.state, "correlation_id", ""),
            progress=progress_cb,
        )
        try:
            answer = await tool.run(call)
        except Exception as error:  # noqa: BLE001 - mapped to words, or raised again
            try:
                failure = _tool_failure(error)
            except Exception:
                await request.app.state.container.access_key_service.record_use(
                    caller, tool.name, refused=True
                )
                raise
            raise _ToolRefused(failure) from None
    except _ToolRefused as refused:
        return (
            {"content": [{"type": "text", "text": refused.message}], "isError": True},
            tool.name,
            True,
        )
    from fastapi.encoders import jsonable_encoder

    encoded_answer = jsonable_encoder(answer)
    text = json.dumps(encoded_answer, ensure_ascii=False, separators=(",", ":"))
    return (
        {
            "content": [{"type": "text", "text": text}],
            "structuredContent": encoded_answer,
            "isError": False,
        },
        tool.name,
        False,
    )


class _ToolRefused(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _log(caller: MachineCaller | None, method: str, tool: str | None, outcome: str) -> None:
    log_event(
        logger,
        "mcp.request",
        method=method[:60],
        tool=tool,
        key_id=caller.key.id if caller else None,
        workspace_id=caller.key.workspace_id if caller else None,
        outcome=outcome,
    )


async def _read_capped(request: Request) -> bytes:
    """The body, read only up to the cap: a chunked body has no length to check first."""
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY_BYTES:
            raise _Refusal(413, INVALID_REQUEST, "That request is too large.")
    return bytes(body)


def _valid_id(value: Any) -> bool:
    """MCP request ids are strings or integers (never null, a boolean or a structure)."""
    return isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool))


def _parse_progress_token(params: dict, message_id: Any) -> str | int:
    raw_meta = params.get("_meta")
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    token = meta.get("progressToken")
    if token is None:
        return f"pt_{message_id}"
    if isinstance(token, bool) or not isinstance(token, (str, int)):
        raise _Refusal(
            200,
            INVALID_PARAMS,
            "progressToken must be a string or an integer.",
        )
    return token


def _wants_sse(request: Request, params: dict) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    if "text/event-stream" not in accept:
        return False
    raw_meta = params.get("_meta")
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    has_progress_token = meta.get("progressToken") is not None
    sse_only = "application/json" not in accept
    return has_progress_token or sse_only


def _wants_stateful_session(request: Request) -> bool:
    mode = (request.headers.get("mcp-session-mode") or "").lower().strip()
    if mode == "stateless":
        return False
    if mode == "stateful":
        return True
    # Standard Streamable HTTP MCP clients advertise Accept: application/json, text/event-stream.
    accept = (request.headers.get("accept") or "").lower()
    return "text/event-stream" in accept


@router.post("/mcp", include_in_schema=False)
async def mcp_endpoint(request: Request) -> Response:
    caller: MachineCaller | None = None
    message_id: Any = None
    method = ""
    try:
        if not _origin_allowed(request):
            raise _Refusal(403, INVALID_REQUEST, "Requests from that web page are not allowed.")
        caller = await _caller(request)
        sessions = _sessions(request)
        session_id = request.headers.get("mcp-session-id")
        if session_id:
            session = sessions.get(
                session_id, key_id=caller.key.id, workspace_id=caller.key.workspace_id
            )
            if session is None:
                raise _Refusal(404, INVALID_REQUEST, "That MCP session was not found or expired.")
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            raise _Refusal(413, INVALID_REQUEST, "That request is too large.")
        body = await _read_capped(request)
        try:
            message = json.loads(body)
        except (ValueError, RecursionError):
            raise _Refusal(400, PARSE_ERROR, "The request is not valid JSON.") from None
        if not isinstance(message, dict):
            raise _Refusal(400, INVALID_REQUEST, "Send one JSON-RPC message per request.")
        if "method" not in message and ("result" in message or "error" in message):
            _log(caller, "response", None, "accepted")
            return Response(status_code=202)
        if "id" in message and not _valid_id(message["id"]):
            raise _Refusal(400, INVALID_REQUEST, "A request id must be a string or a whole number.")
        message_id = message.get("id")
        named = message.get("method")
        method = named if isinstance(named, str) else ""
        if message.get("jsonrpc") != "2.0" or not method:
            raise _Refusal(400, INVALID_REQUEST, "That is not a JSON-RPC 2.0 request.")
        params = message.get("params") or {}
        if not isinstance(params, dict):
            raise _Refusal(400, INVALID_PARAMS, "params must be an object.")
        if "id" not in message:
            # Validate protocol version headers even on JSON-RPC notifications.
            _protocol(request, method, params)
            _log(caller, method, None, "notification")
            return Response(status_code=202)
        version, modern = _protocol(request, method, params)

        # Stateful SSE streaming for tools/call when requested with progressToken or SSE-only Accept
        if method == "tools/call" and _wants_sse(request, params):
            return await _stream_tool_call(
                request,
                caller,
                message_id,
                params,
                modern=modern,
                session_id=session_id,
            )

        resp_headers: dict[str, str] = {}
        if method == "initialize" and not modern and _wants_stateful_session(request):
            try:
                created = sessions.create(
                    workspace_id=caller.key.workspace_id,
                    key_id=caller.key.id,
                    protocol_version=version,
                )
            except RateLimitedError as error:
                raise _Refusal(
                    429, RATE_LIMITED, error.detail, headers={"Retry-After": "30"}
                ) from None
            resp_headers["Mcp-Session-Id"] = created.session_id

        result = await _dispatch(request, caller, method, params, version, modern)
        if modern:
            result.setdefault("resultType", "complete")
            result.setdefault("_meta", {})[f"{META}serverInfo"] = _server_info(request)
        return _answer(200, {"jsonrpc": "2.0", "id": message_id, "result": result}, resp_headers)
    except _Refusal as refusal:
        _log(caller, method, None, f"refused_{refusal.status}")
        return _answer(
            refusal.status,
            _error(message_id, refusal.code, refusal.message, refusal.data),
            refusal.headers,
        )
    except Exception:
        logger.exception("mcp.request.failed", extra={"method": method[:60]})
        return _answer(500, _error(message_id, INTERNAL_ERROR, "Something went wrong."))


async def _stream_tool_call(
    request: Request,
    caller: MachineCaller,
    message_id: Any,
    params: dict,
    *,
    modern: bool,
    session_id: str | None,
) -> Response:
    """Execute ``tools/call`` concurrently and stream live ``notifications/progress`` + final response."""
    progress_token = _parse_progress_token(params, message_id)
    # Validate tool existence and argument structure before opening the SSE response so
    # invalid tool names / malformed params still return synchronous JSON-RPC errors.
    name = params.get("name")
    if not isinstance(name, str) or name not in ALL_TOOLS:
        raise _Refusal(200, INVALID_PARAMS, f"There is no tool called {str(name)[:60]!r}.")
    raw_args = params.get("arguments") or {}
    if not isinstance(raw_args, dict):
        raise _Refusal(200, INVALID_PARAMS, "Tool arguments must be an object.")

    queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=128)

    async def _on_progress(progress: float, total: float | None, msg: str) -> None:
        frame = format_progress_notification(progress_token, progress, total, msg)
        await queue.put(format_sse_frame(frame))

    async def _runner() -> None:
        try:
            result, tool_name, refused = await _call_tool(
                request, caller, params, progress_cb=_on_progress
            )
            await request.app.state.container.access_key_service.record_use(
                caller, tool_name, refused=refused
            )
            _log(caller, "tools/call", tool_name, "refused" if refused else "ok")
            if modern:
                result.setdefault("resultType", "complete")
                result.setdefault("_meta", {})[f"{META}serverInfo"] = _server_info(request)
            await queue.put(
                format_sse_frame({"jsonrpc": "2.0", "id": message_id, "result": result})
            )
        except _Refusal as refusal:
            _log(caller, "tools/call", name, f"refused_{refusal.status}")
            await queue.put(
                format_sse_frame(_error(message_id, refusal.code, refusal.message, refusal.data))
            )
        except Exception:
            logger.exception("mcp.stream_tool.failed", extra={"tool": name[:60]})
            await queue.put(
                format_sse_frame(_error(message_id, INTERNAL_ERROR, "Something went wrong."))
            )
        finally:
            await queue.put(None)

    async def _gen() -> AsyncIterator[bytes]:
        task = asyncio.create_task(_runner())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()

    headers = {"Cache-Control": "no-cache"}
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    return StreamingResponse(_gen(), media_type="text/event-stream", headers=headers)


async def _dispatch(
    request: Request,
    caller: MachineCaller,
    method: str,
    params: dict,
    version: str,
    modern: bool,
) -> dict[str, Any]:
    container = request.app.state.container
    if method == "initialize" and not modern:
        _log(caller, method, None, "ok")
        return {
            "protocolVersion": version,
            "capabilities": _capabilities(),
            "serverInfo": _server_info(request),
            "instructions": INSTRUCTIONS,
        }
    if method == "server/discover" and modern:
        _log(caller, method, None, "ok")
        return {
            "supportedVersions": list(SUPPORTED_VERSIONS),
            "capabilities": _capabilities(),
            "instructions": INSTRUCTIONS,
            "ttlMs": 3_600_000,
            "cacheScope": "private",
        }
    if method == "ping" and not modern:
        return {}
    if method == "tools/list":
        _log(caller, method, None, "ok")
        listed: dict[str, Any] = {"tools": [tool.definition() for tool in tools_for(caller)]}
        if modern:
            listed.update({"ttlMs": 60_000, "cacheScope": "private"})
        return listed
    if method == "tools/call":
        result, tool, refused = await _call_tool(request, caller, params)
        await container.access_key_service.record_use(caller, tool, refused=refused)
        _log(caller, method, tool, "refused" if refused else "ok")
        return result
    if method == "resources/list":
        try:
            resources = await list_resources(container, caller)
        except DomainError as error:
            _log(caller, method, "resource:list", "refused")
            raise _Refusal(200, INVALID_PARAMS, error.detail) from None
        _log(caller, method, None, "ok")
        return {"resources": resources}
    if method == "resources/templates/list":
        _log(caller, method, None, "ok")
        return {"resourceTemplates": list_resource_templates()}
    if method == "resources/read":
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            raise _Refusal(200, INVALID_PARAMS, "uri is required.")
        try:
            res, metric = await read_resource(container, caller, uri.strip())
        except DomainError as error:
            await container.access_key_service.record_use(caller, "resource:read", refused=True)
            _log(caller, method, "resource:read", "refused")
            raise _Refusal(200, INVALID_PARAMS, error.detail) from None
        await container.access_key_service.record_use(caller, metric, refused=False)
        _log(caller, method, metric, "ok")
        return res
    if method == "prompts/list":
        _log(caller, method, None, "ok")
        return {"prompts": list_prompts()}
    if method == "prompts/get":
        pname = params.get("name")
        pargs = params.get("arguments")
        if not isinstance(pname, str) or not pname.strip():
            raise _Refusal(200, INVALID_PARAMS, "Prompt name is required.")
        if pargs is not None and not isinstance(pargs, dict):
            raise _Refusal(200, INVALID_PARAMS, "Prompt arguments must be an object.")
        clean_name = pname.strip()
        try:
            prompt_result = get_prompt(clean_name, pargs)
        except DomainError as error:
            # Never store attacker-controlled prompt names in access_key_uses PK.
            await container.access_key_service.record_use(caller, "prompt:unknown", refused=True)
            _log(caller, method, "prompt:unknown", "refused")
            raise _Refusal(200, INVALID_PARAMS, error.detail) from None
        await container.access_key_service.record_use(caller, f"prompt:{clean_name}", refused=False)
        _log(caller, method, f"prompt:{clean_name}", "ok")
        return prompt_result
    raise _Refusal(404 if modern else 200, METHOD_NOT_FOUND, f"Method not found: {method[:60]}")


@router.get("/mcp", include_in_schema=False)
async def mcp_sse_stream(request: Request) -> Response:
    """Open an authenticated per-session SSE stream with keepalive ticks and revocation checks."""
    caller: MachineCaller | None = None
    try:
        if not _origin_allowed(request):
            raise _Refusal(403, INVALID_REQUEST, "Requests from that web page are not allowed.")
        caller = await _caller(request)
        session_id = request.headers.get("mcp-session-id")
        if not session_id:
            raise _Refusal(400, INVALID_REQUEST, "An Mcp-Session-Id header is required.")
        sessions = _sessions(request)
        session = sessions.get(
            session_id, key_id=caller.key.id, workspace_id=caller.key.workspace_id
        )
        if session is None:
            raise _Refusal(404, INVALID_REQUEST, "That MCP session was not found or expired.")
        settings = request.app.state.container.settings
        is_test = getattr(settings, "APP_ENV", "") == "test"
        keepalive_seconds = 0.05 if is_test else 15.0
        max_idle_seconds = 0.12 if is_test else 300.0
        raw_token = _bearer(request)
        client_host = request.client.host if request.client else "unknown"
        key_service: AccessKeyService = request.app.state.container.access_key_service
        _log(caller, "GET /mcp", None, "ok")

        async def _stream() -> AsyncIterator[bytes]:
            yield b": mcp-session-ready\n\n"
            idle_started = time.monotonic()
            while not session.closed:
                if await request.is_disconnected():
                    break
                while not session.queue.empty():
                    ev = session.queue.get_nowait()
                    idle_started = time.monotonic()
                    yield format_sse_frame(ev)
                try:
                    ev = await asyncio.wait_for(session.queue.get(), timeout=keepalive_seconds)
                    idle_started = time.monotonic()
                    yield format_sse_frame(ev)
                except TimeoutError:
                    if session.closed:
                        break
                    # Periodically re-check key revocation on long-lived streams.
                    try:
                        await key_service.authenticate(raw_token, client=client_host)
                    except (UnauthorizedError, RateLimitedError):
                        sessions.revoke_key(session.key_id)
                        break
                    if (time.monotonic() - idle_started) >= max_idle_seconds:
                        break
                    yield b": keepalive\n\n"

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Mcp-Session-Id": session_id},
        )
    except _Refusal as refusal:
        _log(caller, "GET /mcp", None, f"refused_{refusal.status}")
        return _answer(
            refusal.status,
            _error(None, refusal.code, refusal.message, refusal.data),
            refusal.headers,
        )
    except Exception:
        logger.exception("mcp.sse.failed")
        return _answer(500, _error(None, INTERNAL_ERROR, "Something went wrong."))


@router.delete("/mcp", include_in_schema=False)
async def mcp_close_session(request: Request) -> Response:
    """Terminate an authenticated stateful MCP session."""
    caller: MachineCaller | None = None
    try:
        if not _origin_allowed(request):
            raise _Refusal(403, INVALID_REQUEST, "Requests from that web page are not allowed.")
        caller = await _caller(request)
        session_id = request.headers.get("mcp-session-id")
        if not session_id:
            raise _Refusal(400, INVALID_REQUEST, "An Mcp-Session-Id header is required.")
        removed = _sessions(request).delete(
            session_id, key_id=caller.key.id, workspace_id=caller.key.workspace_id
        )
        if not removed:
            raise _Refusal(404, INVALID_REQUEST, "That MCP session was not found or expired.")
        _log(caller, "DELETE /mcp", None, "ok")
        return Response(status_code=204)
    except _Refusal as refusal:
        _log(caller, "DELETE /mcp", None, f"refused_{refusal.status}")
        return _answer(
            refusal.status,
            _error(None, refusal.code, refusal.message, refusal.data),
            refusal.headers,
        )
    except Exception:
        logger.exception("mcp.delete.failed")
        return _answer(500, _error(None, INTERNAL_ERROR, "Something went wrong."))


@router.get("/.well-known/oauth-protected-resource", include_in_schema=False)
@router.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
@router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
async def no_oauth() -> Response:
    """Tell MCP clients explicitly that this server uses personal access keys, not OAuth."""
    return Response(status_code=404)
