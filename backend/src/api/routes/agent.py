"""Agent chat REST routes (stateless).

POST   /agent/chat          — send a message (JSON response)
POST   /agent/chat/stream   — send a message (SSE streaming); the answer is saved as a chat
GET    /agent/chats         — the caller's saved chats, newest first
GET    /agent/chats/{id}    — one saved chat with its history
DELETE /agent/chats/{id}    — delete a saved chat

Conversation history is managed by the frontend and sent with each request; a saved chat is
reopened by loading its history into the page.
"""

import asyncio
import json
import logging

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Any, Callable, List, Optional, TypeVar
from starlette.requests import Request
from starlette.types import Receive, Scope, Send

from ...vector.answer_usage import AnswerUsage
from ...agent.codekb_agent import (
    run_agent_query,
    stream_agent_query,
)
from ...authz.errors import ReadDenied
from ...authz.scope import resolve_scope
from ...authz.startup import require_authorization
from ...persistence.conditional_store import ConditionalStoreError
from ...service.chat_sessions import ChatNotFoundError, ChatTurn, persist_chat_stream
from ...service.codekb_service import CodeKBService, SpaceNotFoundError, agent_hopper_enabled
from ...core.llm_settings import ModelNotAllowed, Workload
from ...core.llm_settings import resolve as resolve_llm_settings
from ...core.logging_utils import get_logger, format_payload
from ...core.token_usage import pricing_url
from ..auth import UserIdentity, current_auth_context, require_current_user

logger = get_logger(__name__)

router = APIRouter()


def _require_agent_hopper_enabled() -> None:
    if not agent_hopper_enabled():
        raise HTTPException(status_code=403, detail="Agent Hopper is disabled on this instance.")


_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

# Shown when authorization is on and the caller can read no spaces at all. We
# don't run the model (and never let an empty scope fall through to "all spaces").
_NO_ACCESS_MESSAGE = "You don't have access to any spaces to search."


class AgentRequest(BaseModel):
    """Request body for agent endpoints."""

    message: str = Field(..., description="Natural language question for the agent")
    space_ids: Optional[List[str]] = Field(
        default=None,
        description=(
            "Space IDs to scope the agent to. Omit (or send null) to search every "
            "space — semantic search then runs unfiltered instead of enumerating "
            "every space id into a metadata filter."
        ),
    )
    mode: str = Field(default="chat", description="Agent mode: 'chat' or 'impact_analysis'")
    history: Optional[List[dict]] = Field(
        default=None,
        description="Prior conversation history (Bedrock message format). Omit for new conversation.",
    )
    model_id: Optional[str] = Field(
        default=None,
        max_length=256,
        description=(
            "Model for this answer, from the deployment's allowed models "
            "(GET /api/config). Omit for the chat default."
        ),
    )
    chat_id: Optional[str] = Field(
        default=None,
        pattern=r"^[0-9a-f]{32}$",
        description="A saved chat to continue. Omit to start a new chat, saved when the answer ends.",
    )


class AgentResponse(BaseModel):
    """Response from the agent."""

    space_ids: Optional[List[str]]
    message: str
    response: str
    history: List[Any]
    token_usage: Optional[dict] = None
    pricing_url: Optional[str] = None
    model_id: Optional[str] = None


_Result = TypeVar("_Result")


def _chat_subject(identity: UserIdentity) -> str:
    return identity.sub or identity.email


async def _chats_call(function: Callable[..., _Result], *arguments: Any) -> _Result:
    """Run a saved-chats call off the event loop, mapping its failures to HTTP errors."""
    try:
        return await asyncio.to_thread(function, *arguments)
    except ChatNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ConditionalStoreError as error:
        logger.error("saved chats could not be read")
        raise HTTPException(status_code=503, detail="Saved chats could not be read.") from error


def _no_access_history(body: AgentRequest) -> list:
    """Conversation history with the user turn and the no-access reply appended."""
    history = list(body.history or [])
    history.append({"role": "user", "content": body.message})
    history.append({"role": "assistant", "content": _NO_ACCESS_MESSAGE})
    return history


def _chat_model_id(body: AgentRequest) -> str:
    """The model that will answer: the requested one, or the chat default.

    Raises HTTP 400 for a model that is not allowed, before any answer starts.
    """
    try:
        return resolve_llm_settings(Workload.CHAT, body.model_id).model_id
    except ModelNotAllowed as e:
        raise HTTPException(status_code=400, detail=str(e))


def _model_choice(body: AgentRequest) -> dict:
    """The ``model_id`` keyword for the agent call, empty when the caller made no choice."""
    return {} if body.model_id is None else {"model_id": body.model_id}


async def _resolve_agent_scope(request: Request, body: AgentRequest) -> Optional[List[str]]:
    """The agent's space scope — the ids to search, or None for all. No-op when off.

    An explicit id list is all-or-nothing: one unreadable space refuses the request
    (the caller asked for exactly those). ``None`` means "all readable", filtered
    not refused (an expired token leaves the public spaces). Runs off the loop; a
    down provider, or an expired token on an explicit list, raises AuthzError.
    """
    if not require_authorization():
        return body.space_ids
    ctx = current_auth_context(request)
    space_ids = await asyncio.to_thread(resolve_scope, ctx, body.space_ids)
    if body.space_ids is not None:
        inaccessible = sorted(set(body.space_ids) - set(space_ids))
        if inaccessible:
            raise ReadDenied(
                "You don't have access to all the selected spaces: " + ", ".join(inaccessible)
            )
    return space_ids


@router.post("/chat", response_model=AgentResponse)
async def agent_chat(body: AgentRequest, request: Request) -> dict:
    """Send a message to the CodeKB agent (full response)."""
    require_current_user(request)
    _require_agent_hopper_enabled()
    model_id = _chat_model_id(body)
    space_ids = await _resolve_agent_scope(request, body)
    # Authz on, nothing readable → answer without running the model (and never let
    # an empty scope fall through to "all spaces").
    if require_authorization() and not space_ids:
        return {
            "space_ids": [],
            "message": body.message,
            "response": _NO_ACCESS_MESSAGE,
            "history": _no_access_history(body),
            "token_usage": None,
            "pricing_url": pricing_url(),
        }
    logger.info(
        f"Agent query for {space_ids or '<all spaces>'} (mode={body.mode}, "
        f"history_len={len(body.history) if body.history else 0}, prompt_chars={len(body.message)})"
    )
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug(f"Agent query prompt: {format_payload(body.message)}")
    try:
        response_text, updated_history, token_usage = await asyncio.to_thread(
            run_agent_query,
            space_ids,
            body.message,
            mode=body.mode,
            history=body.history,
            **_model_choice(body),
        )
        return {
            "space_ids": space_ids,
            "message": body.message,
            "response": response_text,
            "history": updated_history,
            "token_usage": token_usage,
            "pricing_url": pricing_url(),
            "model_id": model_id,
        }
    except SpaceNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Agent error for {space_ids or '<all spaces>'}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Agent request failed")


class _ClosingStreamingResponse(StreamingResponse):
    """Closes its event generator however the response ends.

    A client that leaves while an event is being written would otherwise leave the generator
    suspended until it is garbage collected, with the model still answering.
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.body_iterator.aclose()


@router.post("/chat/stream")
async def agent_chat_stream(body: AgentRequest, request: Request):
    """Send a message to the CodeKB agent with SSE streaming.

    Returns a stream of Server-Sent Events:
      - event: chat        — a new saved chat only, first (data: {chat_id})
      - event: usage       — a tool cycle's model call finished (data: {token_usage} so far)
      - event: tool_start  — agent is calling a tool (data: {tool, input})
      - event: tool_done   — tool finished (data: {toolUseId})
      - event: tool_result — tool output (data: {toolUseId, result})
      - event: reasoning   — incremental thinking text (data: {text})
      - event: text        — incremental text (data: {text})
      - event: done        — final response (data: {response, token_usage, pricing_url, model_id,
                             chat_id}); chat_saved is false instead of chat_id when saving failed
    """
    subject = _chat_subject(require_current_user(request))
    _require_agent_hopper_enabled()
    model_id = _chat_model_id(body)
    # Resolve scope BEFORE the stream starts: once SSE is flowing we can't return
    # an HTTP error, so an AuthzError here must surface as a normal response.
    space_ids = await _resolve_agent_scope(request, body)
    sessions = CodeKBService.instance().chats
    if body.chat_id is not None:
        await _chats_call(sessions.require_owned, subject, body.chat_id)
    if require_authorization() and not space_ids:
        return StreamingResponse(
            _no_access_stream(body), media_type="text/event-stream", headers=_SSE_HEADERS
        )
    logger.info(
        f"Agent stream for {space_ids or '<all spaces>'} (mode={body.mode}, "
        f"history_len={len(body.history) if body.history else 0}, prompt_chars={len(body.message)})"
    )
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug(f"Agent stream prompt: {format_payload(body.message)}")

    usage = AnswerUsage()
    events = stream_agent_query(
        space_ids,
        body.message,
        mode=body.mode,
        history=body.history,
        usage=usage,
        **_model_choice(body),
    )
    if sessions.enabled:
        turn = ChatTurn(body.message, body.history or [], body.mode, body.space_ids, model_id)
        events = persist_chat_stream(events, sessions, subject, body.chat_id, turn, usage.stopped)
    return _ClosingStreamingResponse(events, media_type="text/event-stream", headers=_SSE_HEADERS)


async def _no_access_stream(body: AgentRequest):
    """A one-event SSE stream: the done event carrying the no-access reply."""
    payload = {"response": _NO_ACCESS_MESSAGE, "history": _no_access_history(body)}
    yield f"event: done\ndata: {json.dumps(payload)}\n\n"


@router.get("/chats")
async def list_chats(request: Request) -> list[dict]:
    """The caller's saved chats, newest first."""
    subject = _chat_subject(require_current_user(request))
    _require_agent_hopper_enabled()
    return await _chats_call(CodeKBService.instance().chats.list_chats, subject)


@router.get("/chats/{chat_id}")
async def get_chat(chat_id: str, request: Request) -> dict:
    """One of the caller's saved chats; another user's chat is not found."""
    subject = _chat_subject(require_current_user(request))
    _require_agent_hopper_enabled()
    chat = await _chats_call(CodeKBService.instance().chats.get_chat, subject, chat_id)
    return {**chat, "pricing_url": pricing_url()}


@router.delete("/chats/{chat_id}", status_code=204)
async def delete_chat(chat_id: str, request: Request) -> None:
    """Delete one of the caller's saved chats; another user's chat is not found."""
    subject = _chat_subject(require_current_user(request))
    _require_agent_hopper_enabled()
    await _chats_call(CodeKBService.instance().chats.delete_chat, subject, chat_id)
