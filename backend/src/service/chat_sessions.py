"""Saved Agent Hopper chats: ownership, history building and saving at the end of an answer.

The browser keeps sending the conversation in ``history`` (the agent is stateless), so the
saved history is the history of the request plus the user message and the final answer.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from ..core.config import get_positive_int, require_config
from ..core.token_usage import TokenUsage
from ..persistence.chat_store import SCHEMA_VERSION, ChatStore, is_valid_chat_id
from ..persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from .audit_log import utc_now
from .errors import ServiceError

logger = logging.getLogger(__name__)

MAX_TITLE_CHARS: Final = 80
_SAVED_ROLES: Final = frozenset({"user", "assistant"})


class ChatNotFoundError(ServiceError):
    """A chat that does not exist or belongs to someone else; the two are not told apart."""

    def __init__(self) -> None:
        super().__init__("Chat not found.", status_code=404)


@dataclass(frozen=True)
class ChatTurn:
    """What the user sent with one question."""

    message: str
    history: list[dict[str, Any]]
    mode: str
    space_ids: list[str] | None
    model_id: str | None


def _saved_history(items: list[Any]) -> list[dict[str, str]]:
    return [
        {"role": item["role"], "content": item["content"]}
        for item in items
        if isinstance(item, dict)
        and item.get("role") in _SAVED_ROLES
        and isinstance(item.get("content"), str)
    ]


def _title_of(history: list[dict[str, str]]) -> str:
    first_question = next((item["content"] for item in history if item["role"] == "user"), "")
    return " ".join(first_question.split())[:MAX_TITLE_CHARS]


class ChatSessions:
    """Saves, lists, reopens and deletes the chats of the calling user."""

    def __init__(self, store: ChatStore, clock: Callable[[], datetime] = utc_now) -> None:
        self._store = store
        self._clock = clock

    @classmethod
    def from_config(cls, kb_manager: KnowledgeBaseManager) -> ChatSessions:
        return cls(
            ChatStore(ConditionalObjectStore(kb_manager.s3_client, kb_manager._get_s3_bucket()))
        )

    @property
    def store(self) -> ChatStore:
        return self._store

    @property
    def enabled(self) -> bool:
        return bool(require_config("chats.enabled"))

    def require_owned(self, subject: str, chat_id: str) -> dict[str, Any]:
        """The stored chat. Raises ChatNotFoundError unless it exists and ``subject`` owns it."""
        if not self.enabled or not is_valid_chat_id(chat_id):
            raise ChatNotFoundError()
        chat = self._store.get(subject, chat_id)
        if chat is None or chat["owner_subject"] != subject:
            raise ChatNotFoundError()
        return chat

    def save_answer(
        self,
        subject: str,
        chat_id: str | None,
        request: ChatTurn,
        answer_text: str,
        stopped: bool,
        token_usage: dict[str, Any] | None,
        new_chat_id: str | None = None,
        failed: bool = False,
        answer_id: str | None = None,
    ) -> str:
        """Save the conversation after an answer and return the chat id.

        Without ``chat_id`` a new chat is created, as ``new_chat_id`` when given. Raises ChatNotFoundError for an id that
        ``subject`` does not own.
        """
        history = _saved_history(request.history) + [
            {"role": "user", "content": request.message},
            {"role": "assistant", "content": answer_text},
        ]
        now = self._clock().isoformat()
        if chat_id is None:
            chat = {
                "schema_version": SCHEMA_VERSION,
                "chat_id": new_chat_id or uuid.uuid4().hex,
                "owner_subject": subject,
                "title": _title_of(history),
                "created_at": now,
            }
        else:
            chat = self.require_owned(subject, chat_id)
        # A chat saved before totals were kept has only its last answer's usage.
        total = chat.get("usage_total", chat.get("token_usage"))
        pending = chat.pop("pending_usage", None)
        if pending and pending["answer_id"] != answer_id:
            total = _added_usage(total, pending["usage"])
        chat.update(
            model_id=request.model_id,
            mode=request.mode,
            space_ids=request.space_ids,
            updated_at=now,
            history=history,
            stopped=stopped,
            failed=failed,
            token_usage=token_usage,
            usage_total=_added_usage(total, token_usage),
        )
        size = self._store.put(subject, chat)
        logger.info(
            "chat saved",
            extra={"chat_id": chat["chat_id"], "turns": len(history) // 2, "bytes": size},
        )
        return chat["chat_id"]

    def save_pending_usage(
        self,
        subject: str,
        chat_id: str,
        request: ChatTurn,
        answer_id: str,
        token_usage: dict[str, Any],
        is_new_chat: bool = False,
    ) -> None:
        """Keep what a running answer has used, in case its end is never saved.

        A new chat is created for it, holding the question and no answer yet.
        """
        if is_new_chat and self._store.get(subject, chat_id) is None:
            self.save_answer(subject, None, request, "", True, None, chat_id)
        chat = self.require_owned(subject, chat_id)
        pending = chat.get("pending_usage")
        if pending and pending["answer_id"] != answer_id:
            chat["usage_total"] = _added_usage(chat.get("usage_total"), pending["usage"])
        chat["pending_usage"] = {"answer_id": answer_id, "usage": token_usage}
        self._store.put(subject, chat)

    def get_chat(self, subject: str, chat_id: str) -> dict[str, Any]:
        chat = self.require_owned(subject, chat_id)
        if pending := chat.get("pending_usage"):
            chat = {
                **chat,
                "token_usage": chat.get("token_usage") or pending["usage"],
                "usage_total": _added_usage(chat.get("usage_total"), pending["usage"]),
            }
        answer = {
            key: chat.get(key)
            for key in (
                "chat_id",
                "title",
                "model_id",
                "created_at",
                "updated_at",
                "history",
                "stopped",
                "failed",
                "token_usage",
                "usage_total",
                "mode",
                "space_ids",
            )
        }
        # True while an answer is being written, and for good if its process was killed.
        return {**answer, "pending": "pending_usage" in chat}

    def list_chats(self, subject: str) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        chats = self._store.list(subject, get_positive_int("chats.list_limit"))
        return [
            {key: chat[key] for key in ("chat_id", "title", "model_id", "updated_at", "stopped")}
            for chat in chats
        ]

    def delete_chat(self, subject: str, chat_id: str) -> None:
        self.require_owned(subject, chat_id)
        self._store.delete(subject, chat_id)


def _added_usage(
    total: dict[str, Any] | None, answer: dict[str, Any] | None
) -> dict[str, Any] | None:
    """A chat's usage with one more answer in it; the estimated part is added up too."""
    if not answer:
        return total
    record = TokenUsage.from_dict(total).merge(TokenUsage.from_dict(answer)).to_dict()
    estimates = [usage.get("estimated", {}) for usage in (total or {}, answer)]
    if any(estimates):
        record["estimated"] = {
            side: sum(estimate.get(side, 0) for estimate in estimates)
            for side in ("input", "output")
        }
    return record


def _payload_of(name: str, event: str) -> dict[str, Any] | None:
    """The data of an SSE event called ``name``; None for any other event."""
    if not event.startswith(f"event: {name}\n"):
        return None
    data_line = next(line for line in event.splitlines() if line.startswith("data: "))
    return json.loads(data_line.removeprefix("data: "))


def _save_stopped_answer(
    sessions: ChatSessions,
    subject: str,
    chat_id: str | None,
    turn: ChatTurn,
    answer_text: str,
    token_usage: dict[str, Any] | None,
    new_chat_id: str | None,
    answer_id: str,
) -> None:
    try:
        sessions.save_answer(
            subject,
            chat_id,
            turn,
            answer_text,
            True,
            token_usage,
            new_chat_id,
            answer_id=answer_id,
        )
    except (ConditionalStoreError, ChatNotFoundError):
        logger.error("chat not saved", extra={"chat_id": chat_id}, exc_info=True)


def _save_pending_usage(
    sessions: ChatSessions,
    subject: str,
    chat_id: str,
    turn: ChatTurn,
    answer_id: str,
    token_usage: dict[str, Any],
    is_new_chat: bool,
) -> None:
    try:
        sessions.save_pending_usage(subject, chat_id, turn, answer_id, token_usage, is_new_chat)
    except (ConditionalStoreError, ChatNotFoundError):
        logger.error("chat usage not saved", extra={"chat_id": chat_id}, exc_info=True)


async def persist_chat_stream(
    events: AsyncGenerator[str, None],
    sessions: ChatSessions,
    subject: str,
    chat_id: str | None,
    turn: ChatTurn,
    stopped_usage: Callable[[], dict[str, Any] | None],
) -> AsyncIterator[str]:
    """Pass every event through and save the chat when the answer ends.

    The done event gains ``chat_id``; when the save fails it gains ``chat_saved: false``
    instead, so the answer on screen is never lost. An error event that reports token usage
    saves the chat too, marked failed, and gains ``chat_id``; one without saves nothing. A client
    that goes away before either gets the text streamed so far saved, marked stopped. A new
    chat's id is sent first, in a chat event, because such a client never sees a done event.
    A usage event, sent after each tool cycle, is saved at once: a killed process saves no end.
    """
    new_chat_id = None if chat_id else uuid.uuid4().hex
    answer_parts: list[str] = []
    answer_ended = False
    answer_id = uuid.uuid4().hex
    loop = asyncio.get_running_loop()
    pending_save: asyncio.Future[None] | None = None
    try:
        if new_chat_id:
            yield f"event: chat\ndata: {json.dumps({'chat_id': new_chat_id})}\n\n"
        async for event in events:
            if spent := _payload_of("usage", event):
                pending_save = loop.run_in_executor(
                    None,
                    _save_pending_usage,
                    sessions,
                    subject,
                    chat_id or new_chat_id,
                    turn,
                    answer_id,
                    spent["token_usage"],
                    chat_id is None,
                )
                # Shielded: a stop now must not lose track of a write that goes on.
                await asyncio.shield(pending_save)
            payload = _payload_of("done", event)
            if payload is None:
                text = _payload_of("text", event)
                if text is not None:
                    answer_parts.append(text["text"])
                failure = _payload_of("error", event)
                answer_ended = failure is not None
                if failure is None or "token_usage" not in failure:
                    yield event
                    continue
                try:
                    failure["chat_id"] = await asyncio.to_thread(
                        sessions.save_answer,
                        subject,
                        chat_id,
                        turn,
                        "".join(answer_parts),
                        False,
                        failure["token_usage"],
                        new_chat_id,
                        True,
                        answer_id,
                    )
                except (ConditionalStoreError, ChatNotFoundError):
                    logger.error("chat not saved", extra={"chat_id": chat_id}, exc_info=True)
                    failure["chat_saved"] = False
                yield f"event: error\ndata: {json.dumps(failure)}\n\n"
                continue
            answer_ended = True
            try:
                payload["chat_id"] = await asyncio.to_thread(
                    sessions.save_answer,
                    subject,
                    chat_id,
                    turn,
                    payload["response"],
                    False,
                    payload.get("token_usage"),
                    new_chat_id,
                    answer_id=answer_id,
                )
            except (ConditionalStoreError, ChatNotFoundError):
                logger.error("chat not saved", extra={"chat_id": chat_id}, exc_info=True)
                payload["chat_saved"] = False
            yield f"event: done\ndata: {json.dumps(payload, default=str)}\n\n"
    except (asyncio.CancelledError, GeneratorExit):
        # Closed first, so that the usage is read once the model can spend no more.
        await events.aclose()
        if not answer_ended:
            answer_text = "".join(answer_parts)
            token_usage = stopped_usage()
            save = functools.partial(
                loop.run_in_executor,
                None,
                _save_stopped_answer,
                sessions,
                subject,
                chat_id,
                turn,
                answer_text,
                token_usage,
                new_chat_id,
                answer_id,
            )
            # Not awaited: an await in a cancelled task can be cancelled again. It follows a
            # usage write still under way, which would otherwise overwrite it.
            if pending_save is not None and not pending_save.done():
                pending_save.add_done_callback(lambda _: save())
            else:
                save()
            logger.info(
                "chat stream stopped by client",
                extra={"chat_id": chat_id or new_chat_id, "partial_chars": len(answer_text)},
            )
        raise
