"""e2e tests for per-session document persistence on fastmcp 4 / mcp 2 (streamable HTTP).

Every MCP request names its session: a ``session_id`` minted by ``create_session``, a
required, non-null argument of every session-state tool. There is no per-connection fallback and no
active document (design 01M85RZ1N75F3VW2NMWKRPVA30). These tests prove, over real HTTP and
on both protocol eras:

- a call without a session is rejected with guidance, on every era;
- a document created in one request is still there for later requests (incl. resources,
  which are scoped by the session's token);
- sessions are isolated; a session minted on a stateful connection is owned by it;
- outside a request, direct/programmatic tool use resolves to the shared default store;
- the combiner handover contract: a client that drops WITHOUT a DELETE (park), then
  reattaches with the same ``Mcp-Session-Id``, still owns its session; a DELETE (forget)
  releases it.
"""

import asyncio
import contextlib
import json
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator, Mapping
from types import TracebackType
from typing import Any, cast

import anyio
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp.client.session import ClientSession
from mcp.client.streamable_http import StreamableHTTPTransport
from mcp.shared._context_streams import create_context_streams
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.message import SessionMessage
from mcp.types import InitializedNotification
from mcp_types.version import LATEST_HANDSHAKE_VERSION

from svg_mcp.server import _DEFAULT_STORE, _MINTED_SESSION_STORES, _TOKEN_SESSIONS
from svg_mcp.server import mcp as _mcp_server

# The 2026-07-28 stateless protocol revision.
_MODERN_VERSION = "2026-07-28"

_TIMEOUT_S = 10.0


class _Server:
    """A real streamable-HTTP server over a random loopback port (uvicorn thread)."""

    def __init__(self) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port: int = s.getsockname()[1]
        asgi = _mcp_server.http_app()
        config = uvicorn.Config(asgi, host="127.0.0.1", port=self.port, log_level="error")
        self._uvicorn = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._uvicorn.run, daemon=True)

    def __enter__(self) -> "_Server":
        self._thread.start()
        deadline = time.monotonic() + _TIMEOUT_S
        while not self._uvicorn.started:
            if time.monotonic() > deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.02)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._uvicorn.should_exit = True
        self._thread.join(timeout=_TIMEOUT_S)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"


@pytest.fixture()
def server() -> Iterator[_Server]:
    """A running streamable-HTTP svg-mcp for the duration of the test."""
    _MINTED_SESSION_STORES.clear()
    _TOKEN_SESSIONS.clear()
    with _Server() as s:
        yield s
    _MINTED_SESSION_STORES.clear()
    _TOKEN_SESSIONS.clear()


def _documents_index(text: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(text)
    return data


async def _legacy_client(url: str) -> Client[Any]:
    return Client(url, mode="legacy")


def _resource_text(contents: object) -> str:
    """First resource payload's text (mcp 1/2 differ only in union typing, not runtime)."""
    text: str = cast("Any", contents).text
    return text


async def _legacy_client_auto(url: str) -> Client[Any]:
    """A fastmcp client in default (auto) mode: probes server/discover and negotiates —
    against svg-mcp this lands on the 2026-07-28 stateless era, so identity-less calls
    are per-request and session-aware calls ride the minted-session registry."""
    return Client(url)


def _index_uri(created: Mapping[str, Any]) -> str:
    """The session's documents-index URI, derived from a create_document result's URIs."""
    token = str(created["resources"]["svg"]).removeprefix("svg://").split("/", 1)[0]
    return f"svg://{token}/documents"


def test_cross_call_document_persistence(server: _Server) -> None:
    """A document created in one request survives every later request in its session."""

    async def scenario() -> None:
        async with await _legacy_client(server.url) as client:
            sid = (await client.call_tool("create_session", {})).data["session_id"]
            created = await client.call_tool(
                "create_document", {"width": 400, "height": 200, "session_id": sid}
            )
            document_id = created.data["document_id"]

            # A later HTTP request: the session's store still has the document, and the
            # token-scoped resources reach it.
            index = _documents_index(
                _resource_text((await client.read_resource(_index_uri(created.data)))[0])
            )
            assert [d["id"] for d in index["documents"]] == [document_id]
            svg = _resource_text((await client.read_resource(created.data["resources"]["svg"]))[0])
            assert svg.startswith("<")

            drawn = await client.call_tool(
                "add_rect",
                {
                    "x": 10,
                    "y": 10,
                    "width": 50,
                    "height": 20,
                    "session_id": sid,
                    "document_id": document_id,
                },
            )
            assert not drawn.is_error

    asyncio.run(scenario())


def test_stateful_call_without_a_session_is_rejected(server: _Server) -> None:
    """Handshake-era (stateful) connections no longer get an implicit per-connection
    store: a call without a session_id is rejected with the create_session guidance."""

    async def scenario() -> None:
        async with await _legacy_client(server.url) as client:
            with pytest.raises(ToolError, match="session_id"):
                await client.call_tool("create_document", {"width": 100, "height": 100})

    asyncio.run(scenario())


def test_a_call_without_document_id_is_rejected(server: _Server) -> None:
    """There is no active document: a document tool without document_id fails at the
    schema rather than guessing which document was meant."""

    async def scenario() -> None:
        async with await _legacy_client(server.url) as client:
            sid = (await client.call_tool("create_session", {})).data["session_id"]
            await client.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": sid}
            )
            with pytest.raises(ToolError, match="document_id"):
                await client.call_tool(
                    "add_rect", {"x": 1, "y": 1, "width": 5, "height": 5, "session_id": sid}
                )

    asyncio.run(scenario())


def test_sessions_are_isolated(server: _Server) -> None:
    """Two sessions never see each other's documents."""

    async def scenario() -> None:
        async with await _legacy_client(server.url) as alice:
            sid = (await alice.call_tool("create_session", {})).data["session_id"]
            await alice.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": sid}
            )
        async with await _legacy_client(server.url) as bob:
            sid = (await bob.call_tool("create_session", {})).data["session_id"]
            listed = await bob.call_tool("list_documents", {"session_id": sid})
            assert listed.data["document_ids"] == []
            # Bob's store is fresh: ids restart from the store-local counter.
            created = await bob.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": sid}
            )
            assert created.data["document_id"] == "doc1"

    asyncio.run(scenario())


def test_programmatic_use_uses_shared_default_store() -> None:
    """Direct (non-request) use resolves to the in-process default store."""

    from svg_mcp.server import _store

    assert _store() is _DEFAULT_STORE
    document_id, _ = _DEFAULT_STORE.create(10, 10)
    assert document_id in _DEFAULT_STORE.list_ids()


def test_http_idle_expiry_reaps_parked_session() -> None:
    """The idle bound reaps a session whose client VANISHED without a DELETE (the
    crashed-combiner / vanished-direct-client scenario): mint a session over the stateful
    connection (so the connection owns it), create a document, drop the connection, and
    after the idle bound the owned session and its store are released — pinning the
    bounded-reaping behavior (see `_DEFAULT_IDLE_TIMEOUT_S`)."""
    import socket as _socket  # noqa: PLC0415 — test-local

    with _socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    asgi = _mcp_server.http_app(session_idle_timeout=1.0)
    uvicorn_config = uvicorn.Config(asgi, host="127.0.0.1", port=port, log_level="error")
    uvicorn_server = uvicorn.Server(uvicorn_config)
    thread = threading.Thread(target=uvicorn_server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + _TIMEOUT_S
    while not uvicorn_server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn did not start")
        time.sleep(0.02)
    try:

        async def scenario() -> None:
            # Park a session: raw client creates a document, then drops WITHOUT a DELETE.
            async with _raw_session(f"http://127.0.0.1:{port}/mcp", terminate_on_close=False) as (
                t,
                session,
            ):
                minted = await session.call_tool("create_session", {})
                sid = minted.structured_content["session_id"]
                created = await session.call_tool(
                    "create_document", {"width": 100, "height": 100, "session_id": sid}
                )
                assert not created.is_error
            assert sid in _MINTED_SESSION_STORES  # the parked session still holds its store
            # The vanished client's session idles past the 1.0s bound: reaped. (A CONNECTED
            # session never idles out — the GET stream counts as activity in the SDK.)
            gone_by = time.monotonic() + 10.0
            while sid in _MINTED_SESSION_STORES and time.monotonic() < gone_by:
                await asyncio.sleep(0.05)
            assert sid not in _MINTED_SESSION_STORES, "expired parked session was not reaped"

        asyncio.run(scenario())
    finally:
        uvicorn_server.should_exit = True
        thread.join(timeout=_TIMEOUT_S)


# --- combiner handover contract --------------------------------------------
# The mcp-combiner parks upstream sessions across its own restarts and resumes them
# by reattaching with the SAME Mcp-Session-Id (skip initialize, re-send
# notifications/initialized). That contract only holds if svg-mcp keeps the per-client
# state (and its Connection identity) alive while the client is GONE, which requires:
# (a) the SDK/server not tearing the session down when the client's HTTP connection
#     / GET stream drops without a DELETE (combiner park = drop without DELETE), and
# (b) the idle timeout being off — parked sessions sit idle up to the 1h park TTL.
# These tests pin both sides of that contract over real HTTP with raw mcp 2 protocol
# calls (the combiner's client face), mirroring what its ResumableStreamableHttpTransport
# does. The combiner maintains ids across its own proper restarts; svg-mcp's side of the
# deal is reattach-stability, which is what is proven here.


@contextlib.asynccontextmanager
async def _raw_session(
    url: str,
    *,
    seeded_session_id: str | None = None,
    protocol_version: str | None = None,
    extra_headers: Mapping[str, str] | None = None,
    terminate_on_close: bool = True,
) -> AsyncIterator[tuple[StreamableHTTPTransport, ClientSession]]:
    """A minimal raw mcp 2 streamable-HTTP client — mirrors the SDK's own transport
    composition, plus the era/identity variants svg-mcp must distinguish:

    - legacy reattach (combiner handover): ``seeded_session_id`` — same Mcp-Session-Id,
      skip initialize, re-send notifications/initialized to restart the GET stream;
    - stateless era: ``protocol_version="2026-07-28"`` — no initialize, no Mcp-Session-Id,
      identity carried only by the caller's ``session_id`` tool argument.
    """
    transport = StreamableHTTPTransport(url)
    reattach = seeded_session_id is not None
    if reattach:
        transport.session_id = seeded_session_id
        transport._protocol_version_header = LATEST_HANDSHAKE_VERSION
    elif protocol_version is not None:
        transport._protocol_version_header = protocol_version
    http_client = create_mcp_http_client(headers=dict(extra_headers or {}))

    read_writer, read_stream = create_context_streams[SessionMessage | Exception](0)
    write_stream, write_reader = create_context_streams[SessionMessage](0)

    async with (
        http_client,
        read_writer,
        read_stream,
        write_stream,
        write_reader,
        anyio.create_task_group() as tg,
    ):

        def _start_get_stream() -> None:
            tg.start_soon(transport.handle_get_stream, http_client, read_writer)

        tg.start_soon(
            transport.post_writer,
            http_client,
            write_reader,
            read_writer,
            write_stream,
            _start_get_stream,
            tg,
        )

        async with ClientSession(read_stream, write_stream) as session:
            if reattach:
                await session.send_notification(InitializedNotification())
            else:
                await session.initialize()  # modern-era clients never initialize
            try:
                yield transport, session
            finally:
                if transport.session_id and terminate_on_close:
                    await transport.terminate_session(http_client)
                tg.cancel_scope.cancel()


def test_combiner_reattach_same_session_id_keeps_documents(server: _Server) -> None:
    """The combiner's park/resume: drop without DELETE, then reattach with the same
    Mcp-Session-Id (no initialize) — the connection still owns the session it minted, so
    the parked documents survive and stay reachable."""

    async def scenario() -> None:
        # Parked era: establish a connection, mint, create a document, drop WITHOUT a DELETE.
        async with _raw_session(server.url, terminate_on_close=False) as (transport, session):
            minted = await session.call_tool("create_session", {})
            sid = minted.structured_content["session_id"]
            created = await session.call_tool(
                "create_document", {"width": 400, "height": 200, "session_id": sid}
            )
            document_id = created.structured_content["document_id"]
            index_uri = _index_uri(created.structured_content)
            connection_id = transport.session_id
            assert connection_id is not None

        # Resumed era: the successor attaches with the SAME Mcp-Session-Id, no initialize.
        async with _raw_session(server.url, seeded_session_id=connection_id) as (
            transport,
            session,
        ):
            assert transport.session_id == connection_id
            # The original store counter continues (a fresh store would re-number "doc1").
            created = await session.call_tool(
                "create_document", {"width": 50, "height": 50, "session_id": sid}
            )
            assert created.structured_content["document_id"] != document_id
            # And the parked document is still there, via the resource layer too.
            contents = await session.read_resource(index_uri)
            index = _documents_index(_resource_text(contents.contents[0]))
            assert document_id in [d["id"] for d in index["documents"]]

    asyncio.run(scenario())


def test_combiner_forget_delete_releases_store(server: _Server) -> None:
    """A DELETE (the combiner's forget path) tears the connection down and releases the
    session it owned — nothing lingers after the forget."""
    minted_ids: list[str] = []

    async def scenario() -> None:
        async with _raw_session(server.url, terminate_on_close=True) as (transport, session):
            minted = await session.call_tool("create_session", {})
            minted_ids.append(minted.structured_content["session_id"])
            await session.call_tool(
                "create_document", {"width": 300, "height": 300, "session_id": minted_ids[0]}
            )
            assert transport.session_id is not None
            # The context exit below sends DELETE via terminate_session.

    asyncio.run(scenario())
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and minted_ids[0] in _MINTED_SESSION_STORES:
        time.sleep(0.02)
    assert minted_ids[0] not in _MINTED_SESSION_STORES, "DELETE did not release the session"


# --- 2026-era (stateless) identity -------------------------------------------
# A 2026-era connection has no durable wire identity: every request is its own
# Connection, born and discarded. Per-session documents there ride a *minted* session
# id — the required `session_id` argument (the combiner passes tool arguments through,
# so the model supplies the id itself) —
# validated through fastmcp's session framework on every resolve.


def test_2026_minted_sessions_are_bearer_on_stateless_links(server: _Server) -> None:
    """On a real 2026 stateless link, mints are UNBOUND (no durable wire identity to bind
    to — each request is its own connection), so the unguessable minted id is the
    capability: documents persist across a client's own requests AND across distinct
    clients that present the same id. Auth (principal-scoped get_session) is the wall
    when ids may leak; the id is unguessable otherwise."""

    async def scenario() -> None:
        async with await _legacy_client_auto(server.url) as alice:
            minted = await alice.call_tool("create_session", {})
            session_id = minted.data["session_id"]
            created = await alice.call_tool(
                "create_document", {"width": 400, "height": 200, "session_id": session_id}
            )
            assert not created.is_error

        # Bob's own client connection — stateless bearer: the same id resolves and
        # continues the original store (the counter does not restart).
        async with await _legacy_client_auto(server.url) as bob:
            created = await bob.call_tool(
                "create_document", {"width": 400, "height": 200, "session_id": session_id}
            )
            assert not created.is_error
            assert created.data["document_id"] == "doc2"
            assert _MINTED_SESSION_STORES[session_id].list_ids() == ["doc1", "doc2"]

    asyncio.run(scenario())


def test_2026_no_identity_tool_call_is_guided_error(server: _Server) -> None:
    """An identity-less stateless tool call is rejected with recovery guidance, not
    silently written into state that the protocol would discard with the request.
    Uses a default fastmcp client (mode=auto): it probes server/discover and negotiates
    the 2026-07-28 era, so this exercises the real stateless path end-to-end."""

    async def scenario() -> None:
        async with await _legacy_client_auto(server.url) as client:
            with pytest.raises(ToolError, match="session_id"):
                await client.call_tool("create_document", {"width": 100, "height": 100})

    asyncio.run(scenario())


def test_2026_auto_client_sessions_do_not_bleed(server: _Server) -> None:
    """Two concurrent identity-less auto clients are isolated: each request errors with
    the guidance; nothing lands in a shared store — and once a session is minted, that
    client's documents persist across its own requests (stateless era)."""

    async def scenario() -> None:
        async with await _legacy_client_auto(server.url) as first:
            async with await _legacy_client_auto(server.url) as second:
                for attacker, _victim_name in ((first, "first"), (second, "second")):
                    with pytest.raises(ToolError, match="session_id"):
                        await attacker.call_tool("create_document", {"width": 100, "height": 100})
                assert len(_MINTED_SESSION_STORES) == 0
            # The first client mints and now persists across its own requests:
            minted = await first.call_tool("create_session", {})
            sid = minted.data["session_id"]
            created = await first.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": sid}
            )
            minted = await first.call_tool("create_session", {})
            # (idempotent mint just returns a different id; the first one still resolves)
            document = await first.call_tool(
                "describe_document",
                {"session_id": sid, "document_id": created.data["document_id"]},
            )
            assert not document.is_error

    asyncio.run(scenario())


def test_2026_unknown_session_id_rejected(server: _Server) -> None:
    """Only ids minted by create_session resolve; anything else is a load error.
    (Raw-proto variant: per-message identity on a stateless-classified connection.)"""

    async def scenario() -> None:
        async with _raw_session(server.url, protocol_version=_MODERN_VERSION) as (t, session):
            created = await session.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": "never-minted"}
            )
            assert created.is_error
            assert "unknown session_id" in _resource_text(created.content[0])

    asyncio.run(scenario())


def test_2026_sessions_are_isolated(server: _Server) -> None:
    """Two minted sessions get independent stores."""

    async def scenario() -> None:
        async with _raw_session(server.url, protocol_version=_MODERN_VERSION) as (t, session):
            minted_a = await session.call_tool("create_session", {})
            sid_a = minted_a.structured_content["session_id"]
            minted_b = await session.call_tool("create_session", {})
            sid_b = minted_b.structured_content["session_id"]
            assert sid_a != sid_b
            await session.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": sid_a}
            )
            created = await session.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": sid_b}
            )
            # Separate stores: both restart their counters at doc1.
            assert created.structured_content["document_id"] == "doc1"
            assert sid_a in _MINTED_SESSION_STORES and sid_b in _MINTED_SESSION_STORES

    asyncio.run(scenario())


def test_session_id_is_required_and_never_null_in_the_schema(server: _Server) -> None:
    """Every session-state tool requires a non-null session_id in its schema; tools that
    touch no session state take none at all."""

    async def scenario() -> None:
        async with await _legacy_client(server.url) as client:
            tools = {t.name: t for t in await client.list_tools()}
        pure = {
            "list_fonts",
            "render_svg",
            "render_backends",
            "export_formats",
            "measure_text",
            "validate_svg",
        }
        lifecycle = {"create_session", "end_session"}
        for name, t in tools.items():
            schema = t.input_schema
            props = schema.get("properties", {})
            if name in pure or name == "create_session":
                assert "session_id" not in props, name
                continue
            assert "session_id" in schema.get("required", []), name
            assert props["session_id"].get("type") == "string", name  # no null allowed
        assert lifecycle <= set(tools)

    asyncio.run(scenario())


def test_a_null_session_id_is_rejected(server: _Server) -> None:
    async def scenario() -> None:
        async with await _legacy_client(server.url) as client:
            with pytest.raises(ToolError, match="session_id"):
                await client.call_tool(
                    "create_document", {"width": 1, "height": 1, "session_id": None}
                )

    asyncio.run(scenario())


def test_2026_end_session_discards_documents(server: _Server) -> None:
    """end_session invalidates the id and empties the registry; a replayed id starts
    empty instead of resurrecting the ended session's state."""

    async def scenario() -> None:
        async with _raw_session(server.url, protocol_version=_MODERN_VERSION) as (t, session):
            minted = await session.call_tool("create_session", {})
            session_id = minted.structured_content["session_id"]
            ended = await session.call_tool("end_session", {"session_id": session_id})
            assert ended.structured_content["result"] == "session ended"
            replayed = await session.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": session_id}
            )
            assert replayed.is_error
            assert len(_MINTED_SESSION_STORES) == 0

    asyncio.run(scenario())


def test_resources_are_scoped_by_the_session_token(server: _Server) -> None:
    """Resources carry no session argument, so the URI's token names the session. An
    unknown token is refused; a stateless (bearer) session's URIs read from any client."""

    async def scenario() -> None:
        async with await _legacy_client_auto(server.url) as alice:
            sid = (await alice.call_tool("create_session", {})).data["session_id"]
            created = await alice.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": sid}
            )
            index_uri = _index_uri(created.data)
            assert sid not in index_uri  # the token is a hash, never the session id itself
        async with await _legacy_client_auto(server.url) as bob:
            index = _documents_index(_resource_text((await bob.read_resource(index_uri))[0]))
            assert [d["id"] for d in index["documents"]] == ["doc1"]
            with pytest.raises(Exception, match="no such resource"):
                await bob.read_resource("svg://000000000000/documents")

    asyncio.run(scenario())


def test_an_owned_sessions_resources_only_read_from_its_connection(server: _Server) -> None:
    """A session minted on a stateful connection is owned by it for resource reads too."""

    async def scenario() -> None:
        async with await _legacy_client(server.url) as alice:
            sid = (await alice.call_tool("create_session", {})).data["session_id"]
            created = await alice.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": sid}
            )
            index_uri = _index_uri(created.data)
            await alice.read_resource(index_uri)
            async with await _legacy_client(server.url) as bob:
                with pytest.raises(Exception, match="no such resource"):
                    await bob.read_resource(index_uri)

    asyncio.run(scenario())


def test_stateful_minted_session_is_bound_to_its_connection(server: _Server) -> None:
    """A mint made on a stateful connection is OWNED by it: usable across that
    connection's requests, unusable AND unendable from another connection, and it dies
    with its own connection (no replay afterwards). Unbound (stateless-era) mints are
    the bearer case — see the 2026-era tests."""

    async def scenario() -> None:
        async with await _legacy_client(server.url) as alice:
            minted = await alice.call_tool("create_session", {})
            session_id = minted.data["session_id"]
            created = await alice.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": session_id}
            )
            assert not created.is_error

            # Bob, a different stateful connection: alice's id is unusable AND unendable.
            # (fastmcp client defaults to raise_on_error=True, so error results raise.)
            async with await _legacy_client(server.url) as bob:
                with pytest.raises(ToolError, match="different connection"):
                    await bob.call_tool(
                        "create_document",
                        {"width": 100, "height": 100, "session_id": session_id},
                    )
                with pytest.raises(ToolError, match="different connection"):
                    await bob.call_tool("end_session", {"session_id": session_id})

            # Alice still holds it across her own later requests.
            again = await alice.call_tool(
                "create_document", {"width": 100, "height": 100, "session_id": session_id}
            )
            assert not again.is_error

        # Alice leaves: the mint dies with its connection — replay from anyone fails.
        gone_by = time.monotonic() + 10.0
        while _MINTED_SESSION_STORES and time.monotonic() < gone_by:
            await asyncio.sleep(0.05)
        assert session_id not in _MINTED_SESSION_STORES
        async with await _legacy_client(server.url) as carol:
            with pytest.raises(ToolError, match="unknown session_id"):
                await carol.call_tool(
                    "create_document",
                    {"width": 100, "height": 100, "session_id": session_id},
                )

    asyncio.run(scenario())


# --- subscriptions/listen (2026 era) ----------------------------------------
# mcp 2's listen: one client call = one subscription stream, per-client and NOT tied to a
# minted session id; svg-mcp publishes events verbatim and per-stream filters select. The
# per-call `send_resource_updated` path (any era) is already covered by the tests above; the
# bus is the channel that reaches BETWEEN calls.


def test_listen_handler_is_registered_on_the_kernel(server: _Server) -> None:
    """The SDK advertises listChanged/subscribe on 2026 discover only when the handler
    exists; svg-mcp registers it at import; the bus is a working SubscriptionBus."""
    from svg_mcp.server import _LISTEN_BUS

    method = "subscriptions/listen"
    assert method in _mcp_server._mcp_server._request_handlers  # noqa: SLF001 — internal registry
    unsubscribe = _LISTEN_BUS.subscribe(lambda _event: None)
    unsubscribe()


def test_edits_publish_resource_updated_events_to_the_listen_bus(server: _Server) -> None:
    """A mutating tool call fans its change events out through the subscription bus
    (the touched document's token-scoped svg/render URIs and the session's documents index),
    for open listen streams of EVERY client — per-stream filters select."""
    from mcp.server.subscriptions import ResourceUpdated as _RU

    from svg_mcp.server import _LISTEN_BUS

    seen: list[_RU] = []

    async def scenario() -> None:
        async with await _legacy_client(server.url) as client:
            sid = (await client.call_tool("create_session", {})).data["session_id"]
            created = await client.call_tool(
                "create_document", {"width": 300, "height": 200, "session_id": sid}
            )
            document_id = created.data["document_id"]
            unsubscribe = _LISTEN_BUS.subscribe(
                lambda event: seen.append(event) if isinstance(event, _RU) else None
            )
            try:
                await client.call_tool(
                    "add_rect",
                    {
                        "x": 1,
                        "y": 1,
                        "width": 5,
                        "height": 5,
                        "session_id": sid,
                        "document_id": document_id,
                    },
                )
            finally:
                unsubscribe()

            uris = {event.uri for event in seen}
            resources = created.data["resources"]
            assert {
                resources["svg"],
                resources["render"],
                _index_uri(created.data),
            } <= uris
            assert "ui://svg-mcp/widget" not in uris  # shared by all sessions: caller stream only

    asyncio.run(scenario())


def test_a_2026_listen_stream_receives_updates_from_another_connection(
    server: _Server,
) -> None:
    """The real 2026 e2e: one client holds a subscriptions/listen stream; a DIFFERENT
    connection edits; the listener sees the resource event BETWEEN its own calls."""

    async def scenario() -> None:
        from mcp.client.subscriptions import listen
        from mcp.server.subscriptions import ResourceUpdated

        async with await _legacy_client_auto(server.url) as watcher:
            minted = await watcher.call_tool("create_session", {})
            session_id = minted.data["session_id"]
            created = await watcher.call_tool(
                "create_document", {"width": 300, "height": 200, "session_id": session_id}
            )
            document_id = created.data["document_id"]
            svg_uri = created.data["resources"]["svg"]

            # A second, raw connection performs the edit while the watcher just listens.
            async with (
                _raw_session(server.url, extra_headers={}, terminate_on_close=False) as (
                    editor_t,
                    editor,
                ),
                listen(
                    watcher.session,
                    resource_subscriptions=[svg_uri, _index_uri(created.data)],
                ) as stream,
            ):
                drawn = await editor.call_tool(
                    "add_rect",
                    {
                        "x": 1,
                        "y": 1,
                        "width": 5,
                        "height": 5,
                        "session_id": session_id,
                        "document_id": document_id,
                    },
                )
                assert not drawn.is_error
                event = await asyncio.wait_for(anext(stream), timeout=10.0)
                assert event == ResourceUpdated(uri=svg_uri)

    asyncio.run(scenario())


# --- review fixes (2026-11-24) ----------------------------------------------


def test_ending_a_session_drops_its_preview_snapshot(server: _Server) -> None:
    """end_session must stop the preview serving the session's documents."""
    from svg_mcp import preview as _preview
    from svg_mcp.server import _token_for

    async def scenario() -> None:
        async with await _legacy_client(server.url) as client:
            sid = (await client.call_tool("create_session", {})).data["session_id"]
            created = await client.call_tool(
                "create_document", {"width": 10, "height": 10, "session_id": sid}
            )
            did = created.data["document_id"]
            await client.call_tool(
                "start_preview", {"port": 0, "session_id": sid, "document_id": did}
            )
            token = _token_for(sid)
            assert _preview.server.resolve(token, did) is not None
            await client.call_tool("end_session", {"session_id": sid})
            assert _preview.server.resolve(token, did) is None
            assert token not in _TOKEN_SESSIONS

    try:
        asyncio.run(scenario())
    finally:
        _preview.server.shutdown()


def test_set_preview_backdrop_needs_a_session(server: _Server) -> None:
    async def scenario() -> None:
        async with await _legacy_client(server.url) as client:
            with pytest.raises(ToolError, match="session_id"):
                await client.call_tool("set_preview_backdrop", {"backdrop": "white"})

    asyncio.run(scenario())


def test_resources_read_straight_after_create_session(server: _Server) -> None:
    """The token map is filled at mint, so a resource read needs no prior tool call."""
    from svg_mcp.server import _token_for

    async def scenario() -> None:
        async with await _legacy_client_auto(server.url) as client:
            sid = (await client.call_tool("create_session", {})).data["session_id"]
            assert _TOKEN_SESSIONS[_token_for(sid)] == sid
            index = _documents_index(
                _resource_text(
                    (await client.read_resource(f"svg://{_token_for(sid)}/documents"))[0]
                )
            )
            assert index["documents"] == []

    asyncio.run(scenario())


def test_notifications_name_only_the_touched_document(server: _Server) -> None:
    """An edit to one document never names another open document, and the shared widget
    URI stays off the listen bus."""
    from mcp.server.subscriptions import ResourceUpdated as _RU

    from svg_mcp.server import _LISTEN_BUS

    seen: list[str] = []

    async def scenario() -> None:
        async with await _legacy_client(server.url) as client:
            sid = (await client.call_tool("create_session", {})).data["session_id"]
            first = await client.call_tool(
                "create_document", {"width": 10, "height": 10, "session_id": sid}
            )
            second = await client.call_tool(
                "create_document", {"width": 10, "height": 10, "session_id": sid}
            )
            unsubscribe = _LISTEN_BUS.subscribe(
                lambda e: seen.append(e.uri) if isinstance(e, _RU) else None
            )
            try:
                await client.call_tool(
                    "add_rect",
                    {
                        "x": 0,
                        "y": 0,
                        "width": 1,
                        "height": 1,
                        "session_id": sid,
                        "document_id": first.data["document_id"],
                    },
                )
            finally:
                unsubscribe()
            assert first.data["resources"]["svg"] in seen
            assert not set(second.data["resources"].values()) & set(seen)
            assert "ui://svg-mcp/widget" not in seen

    asyncio.run(scenario())


def test_a_call_whose_session_ended_mid_flight_is_refused() -> None:
    """The in-flight half of the end_session race: the store is gone, so _store() refuses
    instead of recreating it, and the preview publisher stands down."""
    from svg_mcp import preview as _preview
    from svg_mcp import server as srv

    sid = "ended-mid-flight"
    token = srv._token_for(sid)
    reset = srv._CURRENT_MINTED_SESSION.set(sid)
    try:
        with pytest.raises(Exception, match="ended while this call was running"):
            srv._store()
        srv._publish_preview()  # no registry entry for the token: must not publish
        assert not _preview.server.known(token)
    finally:
        srv._CURRENT_MINTED_SESSION.reset(reset)


def test_refused_resource_reads_are_indistinguishable(server: _Server) -> None:
    """Unknown token, foreign (owned) session and unknown document give one identical
    error, and it never lists the session's documents."""

    async def scenario() -> None:
        async with await _legacy_client(server.url) as alice:
            sid = (await alice.call_tool("create_session", {})).data["session_id"]
            created = await alice.call_tool(
                "create_document", {"width": 1, "height": 1, "session_id": sid}
            )
            index_uri = _index_uri(created.data)
            token = index_uri.removeprefix("svg://").split("/", 1)[0]
            messages = []
            for uri in (f"svg://{token}/doc9/svg", "svg://000000000000/doc1/svg"):
                with pytest.raises(Exception) as err:
                    await alice.read_resource(uri)
                messages.append(str(err.value).rsplit(": ", 1)[-1])  # drop the echoed URI
            async with await _legacy_client(server.url) as bob:
                with pytest.raises(Exception) as err:
                    await bob.read_resource(created.data["resources"]["svg"])
                messages.append(str(err.value).rsplit(": ", 1)[-1])
        assert len(set(messages)) == 1, messages
        assert messages[0] == "no such resource"

    asyncio.run(scenario())


def test_start_preview_takes_no_host(server: _Server) -> None:
    async def scenario() -> None:
        async with await _legacy_client(server.url) as client:
            tools = {t.name: t for t in await client.list_tools()}
        assert "host" not in tools["start_preview"].input_schema["properties"]

    asyncio.run(scenario())


def test_style_schema_names_only_css_properties() -> None:
    """The style schema lists only hyphenated CSS names and rejects others, so the
    instructions must teach those names, never the snake_case field names."""
    from svg_mcp.schemas import ShapeStyle
    from svg_mcp.server import _INSTRUCTIONS

    schema = ShapeStyle.model_json_schema()
    assert schema.get("additionalProperties") is False
    assert "stroke-width" in schema["properties"] and "stroke_width" not in schema["properties"]
    for snake in ("stroke_width", "font_size", "font_family", "text_anchor", "fill_opacity"):
        assert snake not in _INSTRUCTIONS, snake


def test_health_is_open_and_reports_ok(server: _Server) -> None:
    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/health", timeout=5) as r:
        assert r.status == 200 and json.loads(r.read()) == {"status": "ok"}


def test_health_stays_open_behind_the_bearer() -> None:
    from starlette.middleware import Middleware
    from starlette.testclient import TestClient

    from svg_mcp.inbound_auth import BearerAuthMiddleware

    app = _mcp_server.http_app(
        middleware=[
            Middleware(BearerAuthMiddleware, token="s3cret", is_protected=lambda p: p != "/health")
        ]
    )
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.post("/mcp", json={}).status_code == 401
