"""Preview feedback: comments a person marks on the live preview, queued for the model.

The page (svg_mcp.preview) posts a batch of marks; the model reads them through the
``get_feedback`` / ``wait_for_feedback`` tools and answers with a reply. The loop follows
lavish-axi's review model: the model waits in a blocking call, applies what it got, replies,
and waits again, until either side ends the review.

State is per session token and document, shared between the preview's HTTP threads and the
MCP tools on the asyncio thread, so every access holds one lock. Nothing here touches a
document: callers pass in what they know (the current source, whether an id exists).

A batch moves through receipts the page shows under each sent note, all observed here, never
reported by the model: ``queued`` (sent, waiting for the model) -> ``seen`` (a get/wait took
it) -> ``working`` (the document changed after that) -> ``done`` (the model replied).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, NotRequired, TypedDict

#: Largest request body the page may post (the marks of one send, as JSON).
MAX_BODY_BYTES = 64 * 1024
#: Longest comment kept per mark, and per composer message; longer text is refused.
MAX_COMMENT_CHARS = 4000
#: Most marks in one send.
MAX_MARKS = 50
#: Sends allowed per session token per minute (a flood guard, not a quota).
MAX_SENDS_PER_MINUTE = 30
#: The longest reply the model may post into the page.
MAX_REPLY_CHARS = 8000
#: How much of a review is kept: the last this many conversation entries, and settled
#: (done) batches beyond this many are dropped oldest first. Unsettled ones always stay.
MAX_HISTORY = 200

Receipt = Literal["queued", "seen", "working", "done"]

_SECRET = secrets.token_bytes(32)


def csrf_token(token: str) -> str:
    """The per-session value a page must echo on every post (read from a same-origin GET,
    which a cross-site page cannot read). Derived, so nothing is stored per page."""
    return hmac.new(_SECRET, b"feedback:" + token.encode(), hashlib.sha256).hexdigest()[:32]


def csrf_ok(token: str, presented: str) -> bool:
    return hmac.compare_digest(csrf_token(token), presented)


class Item(TypedDict):
    """One object a mark caught, as the page resolved it from the facade's data-* spec."""

    id: str
    kind: NotRequired[str]
    label: NotRequired[str]
    part: NotRequired[str]
    source: NotRequired[str]
    target: NotRequired[str]


class Region(TypedDict):
    """A mark's anchor in document user units: a dragged rectangle, or a point (w = h = 0)."""

    x: float
    y: float
    w: float
    h: float


@dataclass
class Mark:
    n: int
    comment: str
    items: list[Item]
    region: Region


@dataclass
class Batch:
    id: int
    marks: list[Mark]
    message: str
    ends_review: bool
    sent_at: float
    receipt: Receipt = "queued"
    #: Hash of the document source when the model took the batch: a later publish with a
    #: different source moves the batch to "working".
    seen_source: str | None = None


@dataclass
class Entry:
    """One line of the page's conversation: a sent batch, or a reply from the model."""

    role: Literal["user", "model"]
    at: float
    batch: int | None = None
    text: str = ""


@dataclass
class _Review:
    batches: list[Batch] = field(default_factory=list)
    conversation: list[Entry] = field(default_factory=list)
    waiting: int = 0  # tool calls blocked in wait_for_feedback right now
    ended_by: Literal["user", "model"] | None = None
    next_id: int = 1


def _trim(review: _Review) -> None:  # caller holds the lock
    """Keep a long review bounded: drop the oldest settled batches and entries."""
    while len(review.batches) > MAX_HISTORY and review.batches[0].receipt == "done":
        review.batches.pop(0)
    if len(review.conversation) > MAX_HISTORY:
        del review.conversation[: len(review.conversation) - MAX_HISTORY]


class FeedbackRefused(Exception):
    """A post the store won't accept; ``status`` is the HTTP code the page gets."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _hash(source: str | None) -> str | None:
    return None if source is None else hashlib.sha256(source.encode()).hexdigest()


class FeedbackStore:
    """Every session's reviews, keyed by (session token, document id)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reviews: dict[tuple[str, str], _Review] = {}
        self._sends: dict[str, list[float]] = {}
        #: Called (outside the lock) with a token whenever its pages should re-read feedback.
        self.on_change: Callable[[str], None] | None = None
        #: Called (outside the lock) with (token, document) when what the feedback resource
        #: shows changes: a send, a delivery, a review ending or reopening. Not for presence
        #: or receipts, which would only spam the resource's subscribers.
        self.on_queue: Callable[[str, str], None] | None = None

    def _review(self, token: str, doc: str) -> _Review:  # caller holds the lock
        key = (token, doc)
        review = self._reviews.get(key)
        if review is None:
            review = _Review()
            self._reviews[key] = review
        return review

    def _changed(self, token: str) -> None:
        hook = self.on_change
        if hook is not None:
            hook(token)

    def _queued(self, token: str, docs: set[str]) -> None:
        hook = self.on_queue
        if hook is not None:
            for doc in sorted(docs):
                hook(token, doc)

    # -- the page's side ------------------------------------------------

    def submit(
        self,
        token: str,
        doc: str,
        marks: list[Mark],
        message: str,
        *,
        ends_review: bool = False,
        now: float | None = None,
    ) -> Batch:
        """Queue one send from the page. Refuses an empty send, a review that has ended, and
        more than MAX_SENDS_PER_MINUTE sends a minute for one session."""
        now = time.time() if now is None else now
        if not marks and not message.strip() and not ends_review:
            raise FeedbackRefused(400, "nothing to send")
        with self._lock:
            review = self._review(token, doc)
            if review.ended_by is not None:
                raise FeedbackRefused(409, "this review has ended")
            recent = [t for t in self._sends.get(token, []) if now - t < 60]
            if len(recent) >= MAX_SENDS_PER_MINUTE:
                raise FeedbackRefused(429, "too many sends; wait a minute")
            recent.append(now)
            self._sends[token] = recent
            batch = Batch(review.next_id, marks, message, ends_review, now)
            review.next_id += 1
            review.batches.append(batch)
            review.conversation.append(Entry("user", now, batch=batch.id))
            _trim(review)
            if ends_review:
                review.ended_by = "user"
        self._changed(token)
        self._queued(token, {doc})
        return batch

    def page_state(self, token: str, doc: str) -> dict[str, object]:
        """What the page shows: the conversation with each sent batch's receipt, whether a
        model is waiting, and whether the review ended (and who ended it)."""
        with self._lock:
            review = self._reviews.get((token, doc)) or _Review()
            by_id = {b.id: b for b in review.batches}
            conversation: list[dict[str, object]] = []
            for entry in review.conversation:
                if entry.role == "model":
                    conversation.append({"role": "model", "at": entry.at, "text": entry.text})
                    continue
                batch = by_id[entry.batch] if entry.batch is not None else None
                if batch is None:
                    continue
                conversation.append(
                    {
                        "role": "user",
                        "at": entry.at,
                        "batch": batch.id,
                        "receipt": batch.receipt,
                        "message": batch.message,
                        "ends_review": batch.ends_review,
                        "marks": [
                            {"n": m.n, "comment": m.comment, "items": m.items, "region": m.region}
                            for m in batch.marks
                        ],
                    }
                )
            return {
                "waiting": review.waiting > 0,
                "ended_by": review.ended_by,
                "queued": sum(1 for b in review.batches if b.receipt == "queued"),
                "conversation": conversation,
                "csrf": csrf_token(token),
            }

    # -- the model's side -----------------------------------------------

    def take(
        self, token: str, doc: str | None, source_of: Callable[[str], str | None]
    ) -> list[tuple[str, Batch]]:
        """Deliver every queued batch (of one document, or all of the session's), marking each
        seen. ``source_of(doc)`` gives the document's current source, for the working receipt.
        Delivery consumes: a batch is handed over once."""
        out: list[tuple[str, Batch]] = []
        with self._lock:
            for (tok, did), review in self._reviews.items():
                if tok != token or (doc is not None and did != doc):
                    continue
                for batch in review.batches:
                    if batch.receipt == "queued":
                        batch.receipt = "seen"
                        batch.seen_source = _hash(source_of(did))
                        out.append((did, batch))
        if out:
            self._changed(token)
            self._queued(token, {did for did, _ in out})
        return out

    def peek(self, token: str, doc: str) -> tuple[list[Batch], Literal["user", "model"] | None]:
        """The batches queued for a document and who ended its review, WITHOUT taking them
        (the feedback resource reads this; only get/wait_for_feedback deliver)."""
        with self._lock:
            review = self._reviews.get((token, doc))
            if review is None:
                return [], None
            return [b for b in review.batches if b.receipt == "queued"], review.ended_by

    def pending(self, token: str, doc: str | None) -> int:
        """How many batches are queued and not yet taken."""
        with self._lock:
            return sum(
                1
                for (tok, did), review in self._reviews.items()
                if tok == token and (doc is None or did == doc)
                for b in review.batches
                if b.receipt == "queued"
            )

    def ended(self, token: str, doc: str) -> Literal["user", "model"] | None:
        with self._lock:
            review = self._reviews.get((token, doc))
            return None if review is None else review.ended_by

    def set_waiting(self, token: str, doc: str, delta: int) -> None:
        """A wait_for_feedback call starts (+1) or stops (-1) waiting on a document."""
        with self._lock:
            review = self._review(token, doc)
            review.waiting = max(0, review.waiting + delta)
        self._changed(token)

    def reply(self, token: str, doc: str, text: str, *, now: float | None = None) -> int:
        """Post the model's reply into the page; every batch it has seen becomes done.
        Returns how many batches that settled."""
        text = text.strip()
        if not text:
            return 0
        if len(text) > MAX_REPLY_CHARS:
            text = text[:MAX_REPLY_CHARS] + " …"
        now = time.time() if now is None else now
        with self._lock:
            review = self._review(token, doc)
            settled = 0
            for batch in review.batches:
                if batch.receipt in ("seen", "working"):
                    batch.receipt = "done"
                    settled += 1
            review.conversation.append(Entry("model", now, text=text))
            _trim(review)
        self._changed(token)
        return settled

    def end(self, token: str, doc: str) -> bool:
        """The model ends the review. False if it had already ended."""
        with self._lock:
            review = self._review(token, doc)
            if review.ended_by is not None:
                return False
            review.ended_by = "model"
        self._changed(token)
        self._queued(token, {doc})
        return True

    def reopen(self, token: str, doc: str) -> None:
        """Start a fresh review on a document whose previous one ended: the history stays,
        the page accepts sends again."""
        with self._lock:
            review = self._review(token, doc)
            review.ended_by = None
        self._changed(token)
        self._queued(token, {doc})

    # -- the preview's side ---------------------------------------------

    def note_publish(self, token: str, sources: dict[str, str]) -> None:
        """A document changed: batches the model has seen move to "working"."""
        moved = False
        with self._lock:
            for did, source in sources.items():
                review = self._reviews.get((token, did))
                if review is None:
                    continue
                digest = _hash(source)
                for batch in review.batches:
                    if batch.receipt != "seen":
                        continue
                    if batch.seen_source is None:
                        # Taken before the document was ever published: this publish is the
                        # baseline, not a change.
                        batch.seen_source = digest
                    elif batch.seen_source != digest:
                        batch.receipt = "working"
                        moved = True
        if moved:
            self._changed(token)

    def forget(self, token: str) -> None:
        """The session ended: drop its reviews."""
        with self._lock:
            for key in [k for k in self._reviews if k[0] == token]:
                del self._reviews[key]
            self._sends.pop(token, None)


store = FeedbackStore()


#: The longest id, kind, label or part name accepted for one caught item.
_MAX_FIELD_CHARS = 200
#: Most items one mark may catch (a drag across a dense chart is capped, not refused).
_MAX_ITEMS = 50


def _text(value: object, what: str, limit: int) -> str:
    if not isinstance(value, str):
        raise FeedbackRefused(400, f"{what} must be text")
    if len(value) > limit:
        raise FeedbackRefused(400, f"{what} is longer than {limit} characters")
    return value


def _number(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise FeedbackRefused(400, f"{what} must be a number")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise FeedbackRefused(400, f"{what} must be finite")
    return number


def _item(raw: object) -> Item:
    if not isinstance(raw, dict):
        raise FeedbackRefused(400, "each item must be an object")

    def optional(key: str) -> str | None:
        value = raw.get(key)
        return None if value is None else _text(value, f"item {key}", _MAX_FIELD_CHARS)

    item: Item = {"id": _text(raw.get("id"), "item id", _MAX_FIELD_CHARS)}
    if (kind := optional("kind")) is not None:
        item["kind"] = kind
    if (label := optional("label")) is not None:
        item["label"] = label
    if (part := optional("part")) is not None:
        item["part"] = part
    if (source := optional("source")) is not None:
        item["source"] = source
    if (target := optional("target")) is not None:
        item["target"] = target
    return item


def parse_send(body: object) -> tuple[list[Mark], str, bool]:
    """The page's JSON send as marks, the composer message and whether it ends the review.

    Every field is checked (types, lengths, counts) because the page is not trusted: anyone
    able to post here could otherwise put anything in front of the model. Marks are numbered
    here, 1..n, in the order sent."""
    if not isinstance(body, dict):
        raise FeedbackRefused(400, "the body must be a JSON object")
    raw_marks = body.get("marks", [])
    if not isinstance(raw_marks, list):
        raise FeedbackRefused(400, "marks must be a list")
    if len(raw_marks) > MAX_MARKS:
        raise FeedbackRefused(400, f"at most {MAX_MARKS} marks per send")
    marks: list[Mark] = []
    for n, raw in enumerate(raw_marks, start=1):
        if not isinstance(raw, dict):
            raise FeedbackRefused(400, "each mark must be an object")
        comment = _text(raw.get("comment", ""), "a comment", MAX_COMMENT_CHARS)
        raw_items = raw.get("items", [])
        if not isinstance(raw_items, list):
            raise FeedbackRefused(400, "a mark's items must be a list")
        items = [_item(i) for i in raw_items[:_MAX_ITEMS]]
        region = raw.get("region")
        if not isinstance(region, dict):
            raise FeedbackRefused(400, "a mark needs a region {x, y, w, h}")
        box: Region = {
            "x": _number(region.get("x"), "region x"),
            "y": _number(region.get("y"), "region y"),
            "w": max(0.0, _number(region.get("w", 0), "region w")),
            "h": max(0.0, _number(region.get("h", 0), "region h")),
        }
        if not comment.strip() and not items:
            raise FeedbackRefused(400, f"mark {n} has neither a comment nor any items")
        marks.append(Mark(n, comment, items, box))
    message = _text(body.get("message", ""), "the message", MAX_COMMENT_CHARS)
    ends = body.get("end", False)
    if not isinstance(ends, bool):
        raise FeedbackRefused(400, "end must be true or false")
    return marks, message, ends
