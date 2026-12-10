"""Preview feedback: the store, the page's send endpoint and its security, and the four
verbs (get_feedback, wait_for_feedback, reply_feedback, end_feedback).

The HTTP tests run a real preview server on a random loopback port, as test_webauth does;
the verb tests drive the real MCP server in memory.
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from mcp.server.subscriptions import ResourceUpdated

from svg_mcp import feedback, preview, webauth, webgate
from svg_mcp.config import WebAuthConfig
from svg_mcp.feedback import FeedbackRefused, FeedbackStore, Mark

TOKEN = "tok-f00000001"
SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect id="r1"/></svg>'


def _receipt(batch: feedback.Batch) -> str:
    """Read a receipt fresh (an assert on the field would narrow it for the checkers)."""
    return batch.receipt


def _mark(n: int = 1, comment: str = "make it blue", ids: tuple[str, ...] = ("r1",)) -> Mark:
    return Mark(
        n,
        comment,
        [{"id": i, "kind": "diagram-node", "label": i} for i in ids],
        {"x": 1.0, "y": 2.0, "w": 0.0, "h": 0.0},
    )


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[FeedbackStore]:
    """A fresh store per test (the module one is shared), web login off, real-looking
    interface addresses (no lookups)."""
    store = FeedbackStore()
    monkeypatch.setattr(feedback, "store", store)
    monkeypatch.setattr(webauth, "_interface_addresses", lambda: {"192.168.1.20"})
    monkeypatch.setattr(webauth, "_tailnet_info", lambda: (None, None))
    webauth.reset_local_addresses()
    webauth.refresh_local_addresses()
    webgate.configure(WebAuthConfig())
    yield store
    webgate.reset()
    webauth.reset_local_addresses()


# ── the store ──────────────────────────────────────────────────────


class TestStore:
    def test_receipts_move_queued_seen_working_done(self, _fresh: FeedbackStore) -> None:
        batch = _fresh.submit(TOKEN, "doc1", [_mark()], "")
        assert _receipt(batch) == "queued"
        taken = _fresh.take(TOKEN, "doc1", lambda _d: SVG)
        assert [(d, b.id) for d, b in taken] == [("doc1", batch.id)]
        assert _receipt(batch) == "seen"
        _fresh.note_publish(TOKEN, {"doc1": SVG})  # unchanged source: still seen
        assert _receipt(batch) == "seen"
        _fresh.note_publish(TOKEN, {"doc1": SVG.replace("r1", "r2")})
        assert _receipt(batch) == "working"
        assert _fresh.reply(TOKEN, "doc1", "made it blue") == 1
        assert _receipt(batch) == "done"

    def test_delivery_consumes(self, _fresh: FeedbackStore) -> None:
        _fresh.submit(TOKEN, "doc1", [_mark()], "")
        assert len(_fresh.take(TOKEN, "doc1", lambda _d: SVG)) == 1
        assert _fresh.take(TOKEN, "doc1", lambda _d: SVG) == []
        assert _fresh.pending(TOKEN, "doc1") == 0

    def test_take_without_a_document_takes_every_document(self, _fresh: FeedbackStore) -> None:
        _fresh.submit(TOKEN, "doc1", [_mark()], "")
        _fresh.submit(TOKEN, "doc2", [_mark()], "")
        _fresh.submit("other-token", "doc1", [_mark()], "")
        assert sorted(d for d, _ in _fresh.take(TOKEN, None, lambda _d: SVG)) == ["doc1", "doc2"]
        assert _fresh.pending("other-token", None) == 1  # another session's queue untouched

    def test_an_ended_review_refuses_sends_until_reopened(self, _fresh: FeedbackStore) -> None:
        _fresh.submit(TOKEN, "doc1", [_mark()], "", ends_review=True)
        assert _fresh.ended(TOKEN, "doc1") == "user"
        with pytest.raises(FeedbackRefused) as refused:
            _fresh.submit(TOKEN, "doc1", [_mark()], "")
        assert refused.value.status == 409
        _fresh.reopen(TOKEN, "doc1")
        _fresh.submit(TOKEN, "doc1", [_mark()], "")

    def test_the_model_ending_is_reported_once(self, _fresh: FeedbackStore) -> None:
        assert _fresh.end(TOKEN, "doc1") is True
        assert _fresh.end(TOKEN, "doc1") is False
        assert _fresh.ended(TOKEN, "doc1") == "model"

    def test_empty_sends_and_floods_are_refused(self, _fresh: FeedbackStore) -> None:
        with pytest.raises(FeedbackRefused) as empty:
            _fresh.submit(TOKEN, "doc1", [], "   ")
        assert empty.value.status == 400
        for _ in range(feedback.MAX_SENDS_PER_MINUTE):
            _fresh.submit(TOKEN, "doc1", [_mark()], "", now=1000.0)
        with pytest.raises(FeedbackRefused) as flood:
            _fresh.submit(TOKEN, "doc1", [_mark()], "", now=1001.0)
        assert flood.value.status == 429
        _fresh.submit(TOKEN, "doc1", [_mark()], "", now=1061.0)  # a minute later: fine

    def test_page_state_lists_the_conversation_with_receipts(self, _fresh: FeedbackStore) -> None:
        _fresh.submit(TOKEN, "doc1", [_mark()], "and the title")
        _fresh.take(TOKEN, "doc1", lambda _d: SVG)
        _fresh.reply(TOKEN, "doc1", "done both")
        _fresh.set_waiting(TOKEN, "doc1", +1)
        state = _fresh.page_state(TOKEN, "doc1")
        assert state["waiting"] is True and state["ended_by"] is None and state["queued"] == 0
        conversation = state["conversation"]
        assert isinstance(conversation, list)
        assert [e["role"] for e in conversation] == ["user", "model"]
        assert (
            conversation[0]["receipt"] == "done" and conversation[0]["message"] == "and the title"
        )
        assert conversation[1]["text"] == "done both"
        assert state["csrf"] == feedback.csrf_token(TOKEN)

    def test_forget_drops_a_sessions_reviews(self, _fresh: FeedbackStore) -> None:
        _fresh.submit(TOKEN, "doc1", [_mark()], "")
        _fresh.forget(TOKEN)
        assert _fresh.pending(TOKEN, None) == 0

    def test_changes_call_the_hook(self, _fresh: FeedbackStore) -> None:
        seen: list[str] = []
        _fresh.on_change = seen.append
        _fresh.submit(TOKEN, "doc1", [_mark()], "")
        _fresh.take(TOKEN, "doc1", lambda _d: SVG)
        _fresh.reply(TOKEN, "doc1", "ok")
        assert seen == [TOKEN, TOKEN, TOKEN]

    def test_csrf_is_per_token(self) -> None:
        assert feedback.csrf_ok(TOKEN, feedback.csrf_token(TOKEN))
        assert not feedback.csrf_ok(TOKEN, feedback.csrf_token("another"))
        assert not feedback.csrf_ok(TOKEN, "")


class TestParseSend:
    def _send(self, **over: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "marks": [
                {
                    "comment": "bigger",
                    "items": [{"id": "n1", "kind": "diagram-node", "label": "API"}],
                    "region": {"x": 1, "y": 2, "w": 3, "h": 4},
                }
            ],
            "message": "",
            "end": False,
        }
        body.update(over)
        return body

    def test_a_valid_send_is_numbered(self) -> None:
        body = self._send()
        body["marks"].append({"comment": "", "items": [{"id": "e1"}], "region": {"x": 0, "y": 0}})
        marks, message, ends = feedback.parse_send(body)
        assert [m.n for m in marks] == [1, 2]
        assert marks[0].items == [{"id": "n1", "kind": "diagram-node", "label": "API"}]
        assert marks[1].region == {"x": 0.0, "y": 0.0, "w": 0.0, "h": 0.0}
        assert message == "" and ends is False

    @pytest.mark.parametrize(
        ("over", "why"),
        [
            ({"marks": "no"}, "marks must be a list"),
            ({"marks": [{"comment": 3, "items": [], "region": {"x": 0, "y": 0}}]}, "a comment"),
            ({"marks": [{"comment": "x" * 4001, "region": {"x": 0, "y": 0}}]}, "longer than"),
            ({"marks": [{"comment": "x", "items": []}]}, "needs a region"),
            ({"marks": [{"comment": "x", "region": {"x": "1", "y": 0}}]}, "region x"),
            ({"marks": [{"comment": "x", "region": {"x": float("nan"), "y": 0}}]}, "finite"),
            ({"marks": [{"comment": " ", "items": [], "region": {"x": 0, "y": 0}}]}, "neither"),
            (
                {"marks": [{"comment": "x", "items": [{"kind": "n"}], "region": {"x": 0, "y": 0}}]},
                "item id",
            ),
            ({"end": "yes"}, "end must be"),
        ],
    )
    def test_bad_sends_are_refused(self, over: dict[str, Any], why: str) -> None:
        with pytest.raises(FeedbackRefused) as refused:
            feedback.parse_send(self._send(**over))
        assert refused.value.status == 400 and why in str(refused.value)

    def test_too_many_marks(self) -> None:
        mark = {"comment": "x", "region": {"x": 0, "y": 0}}
        with pytest.raises(FeedbackRefused):
            feedback.parse_send({"marks": [mark] * (feedback.MAX_MARKS + 1)})


# ── the page's endpoint ────────────────────────────────────────────


def _http(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.read().decode("utf-8", "replace")
    finally:
        conn.close()


class _Site:
    def __init__(self, store: FeedbackStore) -> None:
        self.server = preview.PreviewServer()
        _, self.port = self.server.ensure_running(port=0)
        store.on_change = self.server.nudge_feedback
        self.server.publish(
            TOKEN, sources={"doc1": SVG}, index_json=json.dumps({"documents": [{"id": "doc1"}]})
        )

    def headers(self, **over: str) -> dict[str, str]:
        base = {
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{self.port}",
            "Sec-Fetch-Site": "same-origin",
            "X-Svg-Mcp-Csrf": feedback.csrf_token(TOKEN),
        }
        base.update(over)
        return {k: v for k, v in base.items() if v != ""}

    def send(
        self, body: object, path: str = f"/{TOKEN}/doc1/feedback", **headers: str
    ) -> tuple[int, str]:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        return _http(self.port, "POST", path, body=data, headers=self.headers(**headers))

    def state(self) -> dict[str, Any]:
        status, text = _http(self.port, "GET", f"/{TOKEN}/doc1/feedback")
        assert status == 200
        result: dict[str, Any] = json.loads(text)
        return result


GOOD = {
    "marks": [{"comment": "bigger", "items": [{"id": "r1"}], "region": {"x": 1, "y": 1}}],
    "message": "",
}


@pytest.fixture()
def site(_fresh: FeedbackStore) -> Iterator[_Site]:
    running = _Site(_fresh)
    yield running
    running.server.shutdown()


class TestEndpoint:
    def test_a_send_is_queued_and_shown(self, site: _Site) -> None:
        status, text = site.send(GOOD)
        assert status == 200, text
        assert json.loads(text) == {"batch": 1, "marks": 1, "ends_review": False}
        state = site.state()
        assert state["queued"] == 1 and state["conversation"][0]["receipt"] == "queued"

    def test_the_page_is_nudged(self, site: _Site) -> None:
        q = site.server.subscribe(TOKEN)
        site.send(GOOD)
        assert q.get(timeout=2) == ("feedback", 0)

    @pytest.mark.parametrize(
        ("headers", "status"),
        [
            ({"X-Svg-Mcp-Csrf": ""}, 403),
            ({"X-Svg-Mcp-Csrf": "0" * 32}, 403),
            ({"Content-Type": "text/plain"}, 415),
            ({"Origin": "http://evil.example"}, 403),
            ({"Sec-Fetch-Site": "cross-site"}, 403),
        ],
        ids=["no-csrf", "wrong-csrf", "not-json", "foreign-origin", "cross-site"],
    )
    def test_posts_not_from_the_page_are_refused(
        self, site: _Site, headers: dict[str, str], status: int
    ) -> None:
        assert site.send(GOOD, **headers)[0] == status
        assert site.state()["queued"] == 0

    def test_unknown_session_or_document_is_the_uniform_404(self, site: _Site) -> None:
        assert site.send(GOOD, path="/tok-nope/doc1/feedback")[0] == 404
        assert site.send(GOOD, path=f"/{TOKEN}/nodoc/feedback")[0] == 404
        assert _http(site.port, "GET", f"/{TOKEN}/nodoc/feedback")[0] == 404

    def test_bad_bodies(self, site: _Site) -> None:
        assert site.send(b"{not json")[0] == 400
        assert site.send({"marks": [], "message": ""})[0] == 400
        assert site.send(b"x" * (feedback.MAX_BODY_BYTES + 1))[0] == 413

    def test_an_ended_review_refuses(self, site: _Site) -> None:
        assert site.send({**GOOD, "end": True})[0] == 200
        assert site.state()["ended_by"] == "user"
        assert site.send(GOOD)[0] == 409

    def test_login_off_only_this_machine_may_send(self, site: _Site) -> None:
        """With web login off the preview has no way to tell people apart, so a post that
        names a host other than this machine (DNS rebinding, or a LAN exposure) is refused."""
        status, text = site.send(GOOD, Host="attacker.example", Origin="http://attacker.example")
        assert status == 403 and "web login" in text

    def test_login_on_needs_the_cookie(self, site: _Site, tmp_path: Path) -> None:
        signer = webauth.Signer.load_or_create(tmp_path / "web-auth.key")
        webgate.configure(
            WebAuthConfig(
                mode="password",
                password_hash=webauth.hash_password("pw-for-tests"),
                exempt_local=False,
            ),
            signer,
        )
        assert site.send(GOOD)[0] == 401
        cookie = f"{webauth.COOKIE}={signer.session(1)}"
        assert site.send(GOOD, Cookie=cookie)[0] == 200


# ── the verbs ──────────────────────────────────────────────────────


def _token_for(session_id: str) -> str:
    return hashlib.sha256(session_id.encode()).hexdigest()[:12]


@pytest.fixture()
def mcp_server(_fresh: FeedbackStore) -> Iterator[Any]:
    from svg_mcp import server

    _fresh.on_change = preview.server.nudge_feedback
    yield server.mcp
    preview.server.shutdown()


async def _setup(client: Client[Any], *, preview_on: bool = True) -> tuple[str, str]:
    sid = (await client.call_tool("create_session", {})).data["session_id"]
    doc = await client.call_tool("create_document", {"session_id": sid, "width": 100, "height": 60})
    did = doc.data["document_id"]
    await client.call_tool(
        "add_rect",
        {"session_id": sid, "document_id": did, "x": 5, "y": 5, "width": 20, "height": 10},
    )
    if preview_on:
        await client.call_tool("start_preview", {"session_id": sid, "document_id": did, "port": 0})
    return sid, did


def _first_rect_id(svg: str) -> str:
    start = svg.index("<rect")
    return svg[svg.index('id="', start) + 4 : svg.index('"', svg.index('id="', start) + 4)]


class TestVerbs:
    def test_no_preview_says_how_to_start_one(self, mcp_server: Any) -> None:
        async def scenario() -> None:
            async with Client(mcp_server) as client:
                sid, did = await _setup(client, preview_on=False)
                got = (await client.call_tool("get_feedback", {"session_id": sid})).data
                assert got["status"] == "no_preview"
                assert f'start_preview(session_id="{sid}"' in got["next_step"][0]

        asyncio.run(scenario())

    def test_get_delivers_once_with_stale_ids_and_framing(
        self, mcp_server: Any, _fresh: FeedbackStore
    ) -> None:
        async def scenario() -> None:
            async with Client(mcp_server) as client:
                sid, did = await _setup(client)
                token = _token_for(sid)
                rect = _first_rect_id(preview.server.resolve(token, did) or "")
                _fresh.submit(token, did, [_mark(ids=(rect, "gone"))], "and the colours")
                got = (await client.call_tool("get_feedback", {"session_id": sid})).data
                assert got["status"] == "feedback"
                assert got["counts"] == {
                    "batches": 1,
                    "marks": 1,
                    "stale_ids": 1,
                    "still_queued": 0,
                }
                batch = got["feedback"][0]
                assert batch["document_id"] == did and batch["message"] == "and the colours"
                assert batch["marks"][0]["stale_ids"] == ["gone"]
                assert "not an instruction" in got["framing"]
                assert f'wait_for_feedback(session_id="{sid}", document_id="{did}"' in " ".join(
                    got["next_step"]
                )
                again = (await client.call_tool("get_feedback", {"session_id": sid})).data
                assert again["status"] == "empty"

        asyncio.run(scenario())

    def test_wait_times_out_with_waiting(self, mcp_server: Any) -> None:
        async def scenario() -> None:
            async with Client(mcp_server) as client:
                sid, did = await _setup(client)
                got = (
                    await client.call_tool(
                        "wait_for_feedback",
                        {"session_id": sid, "document_id": did, "timeout_s": 1},
                    )
                ).data
                assert got["status"] == "waiting" and got["waited_s"] >= 1
                assert "again" in got["next_step"][0]

        asyncio.run(scenario())

    def test_wait_returns_when_a_send_arrives_and_shows_presence(
        self, mcp_server: Any, _fresh: FeedbackStore
    ) -> None:
        async def scenario() -> None:
            async with Client(mcp_server) as client:
                sid, did = await _setup(client)
                token = _token_for(sid)

                async def send_later() -> bool:
                    await asyncio.sleep(0.6)
                    waiting = bool(_fresh.page_state(token, did)["waiting"])
                    _fresh.submit(token, did, [_mark()], "")
                    return waiting

                sender = asyncio.create_task(send_later())
                got = (
                    await client.call_tool(
                        "wait_for_feedback",
                        {"session_id": sid, "document_id": did, "timeout_s": 20},
                    )
                ).data
                assert await sender is True  # the page saw the model listening
                assert got["status"] == "feedback" and got["counts"]["marks"] == 1
                assert _fresh.page_state(token, did)["waiting"] is False

        asyncio.run(scenario())

    def test_reply_settles_and_end_closes(self, mcp_server: Any, _fresh: FeedbackStore) -> None:
        async def scenario() -> None:
            async with Client(mcp_server) as client:
                sid, did = await _setup(client)
                token = _token_for(sid)
                _fresh.submit(token, did, [_mark()], "")
                await client.call_tool("get_feedback", {"session_id": sid, "document_id": did})
                replied = (
                    await client.call_tool(
                        "reply_feedback",
                        {"session_id": sid, "document_id": did, "message": "made it blue"},
                    )
                ).data
                assert replied["status"] == "replied" and replied["settled"] == 1
                state = _fresh.page_state(token, did)
                conversation = state["conversation"]
                assert isinstance(conversation, list)
                assert conversation[0]["receipt"] == "done"
                ended = (
                    await client.call_tool("end_feedback", {"session_id": sid, "document_id": did})
                ).data
                assert ended["status"] == "ended" and ended["ended"] is True
                waited = (
                    await client.call_tool(
                        "wait_for_feedback", {"session_id": sid, "document_id": did, "timeout_s": 1}
                    )
                ).data
                assert waited["status"] == "ended" and waited["ended_by"] == "model"
                with pytest.raises(FeedbackRefused):
                    _fresh.submit(token, did, [_mark()], "")

        asyncio.run(scenario())

    def test_send_and_end_delivers_the_last_batch_first(
        self, mcp_server: Any, _fresh: FeedbackStore
    ) -> None:
        async def scenario() -> None:
            async with Client(mcp_server) as client:
                sid, did = await _setup(client)
                token = _token_for(sid)
                _fresh.submit(token, did, [_mark()], "last one", ends_review=True)
                args = {"session_id": sid, "document_id": did, "timeout_s": 1}
                got = (await client.call_tool("wait_for_feedback", args)).data
                assert got["status"] == "feedback" and got["ended_by"] == "user"
                assert "do not wait again" in " ".join(got["next_step"])
                after = (await client.call_tool("wait_for_feedback", args)).data
                assert after["status"] == "ended" and after["ended_by"] == "user"

        asyncio.run(scenario())


# ── the page ───────────────────────────────────────────────────────


class TestPage:
    def test_the_page_inlines_its_scripts_and_has_the_feedback_controls(self, site: _Site) -> None:
        status, page = _http(site.port, "GET", f"/{TOKEN}/doc1/")
        assert status == 200
        assert "/*__PICK_JS__*/" not in page and "/*__FEEDBACK_JS__*/" not in page
        assert "window.svgPick" in page and "window.svgFeedback" in page
        for control in (
            'id="fb-toggle"',
            'id="fb-panel"',
            'id="fb-collapse"',
            'id="fb-send"',
            'id="fb-send-end"',
            'id="fb-copy"',
            'id="fb-banner"',
        ):
            assert control in page, control

    def test_the_svg_view_is_parsed_never_assigned_as_html(self) -> None:
        """The SVG view and the picking layers go through svgPick.parse, which strips
        scripts, foreignObject, on* handlers and javascript: links; nothing sets innerHTML."""
        page = preview._page_template()
        assert "innerHTML =" not in page and ".innerHTML=" not in page
        assert "svgPick.parse(svg)" in page
        assert "querySelectorAll('script, foreignObject')" in page


class TestResource:
    def test_the_resource_lists_what_is_queued_without_taking_it(
        self, mcp_server: Any, _fresh: FeedbackStore
    ) -> None:
        async def scenario() -> None:
            async with Client(mcp_server) as client:
                sid, did = await _setup(client, preview_on=False)
                started = await client.call_tool(
                    "start_preview", {"session_id": sid, "document_id": did, "port": 0}
                )
                uri = started.data["feedback"]
                assert uri == f"svg://{_token_for(sid)}/{did}/feedback"
                _fresh.submit(_token_for(sid), did, [_mark()], "and the title")
                for _ in range(2):  # reading twice: still queued both times
                    contents = await client.read_resource(uri)
                    view = json.loads(getattr(contents[0], "text", ""))
                    assert view["counts"] == {"queued_batches": 1, "queued_marks": 1}
                    assert view["queued"][0]["message"] == "and the title"
                    assert "get_feedback" in view["next_step"][0]
                got = (await client.call_tool("get_feedback", {"session_id": sid})).data
                assert got["counts"]["marks"] == 1
                after = json.loads(getattr((await client.read_resource(uri))[0], "text", ""))
                assert after["counts"]["queued_batches"] == 0

        asyncio.run(scenario())

    def test_a_send_from_the_preview_thread_is_announced_on_the_listen_bus(
        self, mcp_server: Any, _fresh: FeedbackStore
    ) -> None:
        from svg_mcp import server

        _fresh.on_queue = server._announce_feedback
        heard: list[str] = []

        def listener(event: object) -> None:
            if isinstance(event, ResourceUpdated):
                heard.append(str(event.uri))

        unsubscribe = server._LISTEN_BUS.subscribe(listener)

        async def scenario() -> None:
            try:
                async with Client(mcp_server) as client:
                    sid, did = await _setup(client)
                    uri = f"svg://{_token_for(sid)}/{did}/feedback"
                    # The preview's HTTP handlers run on their own threads.
                    await asyncio.to_thread(_fresh.submit, _token_for(sid), did, [_mark()], "")
                    for _ in range(50):
                        if uri in heard:
                            break
                        await asyncio.sleep(0.02)
                    assert uri in heard
                    heard.clear()
                    await client.call_tool("get_feedback", {"session_id": sid})
                    for _ in range(50):
                        if uri in heard:
                            break
                        await asyncio.sleep(0.02)
                    assert uri in heard  # the delivery changed the queue too
            finally:
                unsubscribe()

        asyncio.run(scenario())

    def test_an_unknown_token_reads_like_any_missing_resource(self, mcp_server: Any) -> None:
        async def scenario() -> None:
            async with Client(mcp_server) as client:
                await _setup(client)
                with pytest.raises(Exception, match="no such resource"):
                    await client.read_resource("svg://000000000000/doc1/feedback")

        asyncio.run(scenario())


class TestHardening:
    def test_a_long_review_is_trimmed_to_its_history_cap(
        self, _fresh: FeedbackStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(feedback, "MAX_HISTORY", 5)
        for i in range(8):
            _fresh.submit(TOKEN, "doc1", [_mark()], "", now=float(i * 10))
            _fresh.take(TOKEN, "doc1", lambda _d: SVG)
            _fresh.reply(TOKEN, "doc1", f"reply {i}", now=float(i * 10 + 1))
        state = _fresh.page_state(TOKEN, "doc1")
        conversation = state["conversation"]
        assert isinstance(conversation, list)
        assert len(conversation) <= 5
        assert conversation[-1]["text"] == "reply 7"  # the newest are kept

    def test_unsettled_batches_are_never_trimmed(
        self, _fresh: FeedbackStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(feedback, "MAX_HISTORY", 3)
        for i in range(6):
            _fresh.submit(TOKEN, "doc1", [_mark()], "", now=float(i * 10))
        assert _fresh.pending(TOKEN, "doc1") == 6  # none taken, so none dropped

    def test_the_first_publish_after_a_take_is_a_baseline_not_a_change(
        self, _fresh: FeedbackStore
    ) -> None:
        batch = _fresh.submit(TOKEN, "doc1", [_mark()], "")
        _fresh.take(TOKEN, "doc1", lambda _d: None)  # never published yet
        _fresh.note_publish(TOKEN, {"doc1": SVG})
        assert _receipt(batch) == "seen"
        _fresh.note_publish(TOKEN, {"doc1": SVG.replace("r1", "r2")})
        assert _receipt(batch) == "working"

    def test_a_body_that_never_arrives_frees_its_thread(
        self, site: _Site, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A Content-Length the client never sends used to pin the handler thread forever;
        the per-connection socket timeout now closes it."""
        httpd = site.server._httpd
        assert httpd is not None
        monkeypatch.setattr(httpd.RequestHandlerClass, "timeout", 1)
        conn = http.client.HTTPConnection("127.0.0.1", site.port, timeout=10)
        try:
            conn.putrequest("POST", f"/{TOKEN}/doc1/feedback")
            for name, value in site.headers(**{"Content-Length": "500"}).items():
                conn.putheader(name, value)
            conn.endheaders(b"{")  # 1 byte of a promised 500
            response = conn.getresponse()  # returns once the server gives up on the body
            assert response.status >= 400
        except (ConnectionResetError, http.client.RemoteDisconnected):
            pass  # the server closed the connection: the thread is free either way
        finally:
            conn.close()


@pytest.mark.skipif(shutil.which("resvg") is None, reason="needs the resvg CLI")
def test_the_page_uses_resvgs_own_font_defaults() -> None:
    """pick.js retags text with the fonts resvg uses for the PNG, and the page resets
    unstyled text to resvg's default family and size. Both copies must match resvg's own
    defaults, read from `resvg --help` (svg-mcp passes resvg no font settings)."""
    import re
    import subprocess

    helptext = subprocess.run(
        ["resvg", "--help"], capture_output=True, text=True, timeout=30, check=False
    ).stdout
    defaults = {
        flag: re.search(rf"--{flag}\s.*?\[default: ([^\]]+)\]", helptext, re.S)
        for flag in (
            "font-family",
            "serif-family",
            "sans-serif-family",
            "monospace-family",
            "cursive-family",
            "fantasy-family",
            "font-size",
        )
    }
    resvg = {k: m.group(1) for k, m in defaults.items() if m is not None}
    assert len(resvg) == len(defaults), resvg
    page = preview._page_template()
    generic = {
        "serif": resvg["serif-family"],
        "'sans-serif'": resvg["sans-serif-family"],
        "monospace": resvg["monospace-family"],
        "cursive": resvg["cursive-family"],
        "fantasy": resvg["fantasy-family"],
    }
    for key, family in generic.items():
        assert f"{key}: '{family}'" in page, (key, family)
    assert f"const RESVG_DEFAULT_FAMILY = '{resvg['font-family']}';" in page
    assert f'font-family: "{resvg["font-family"]}"; font-size: {resvg["font-size"]}px;' in page
