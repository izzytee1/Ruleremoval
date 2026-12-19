"""Voice agent routes: dispatch a structured intent, and approve/decline
whatever lands in the pending-actions tray. Nothing here does speech
recognition or synthesis — see services/voice_agent.py's module docstring
for exactly what is and is not in scope."""
from __future__ import annotations

import base64
import binascii
import io
import json
import os
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from forge_backend.core.database import db_session
from forge_backend.models import User
from forge_backend.models.voice_agent_entities import PendingAction
from forge_backend.services.voice_agent import VoiceAgentError, approve_pending_action, decline_pending_action, dispatch_intent
from forge_backend.services.voice_command import VoiceCommandError, run_voice_command
from .dependencies import current_user

router = APIRouter(prefix="/api/v1/voice-agent", tags=["voice-agent"])


class PendingActionOut(BaseModel):
    id: str
    action_type: str
    payload: dict
    status: str
    result: dict | None = None
    created_at: str
    resolved_at: str | None = None


class TranscriptOut(BaseModel):
    text: str


class GroqChatOut(BaseModel):
    message: dict


def pending_payload(row: PendingAction) -> dict:
    return {
        "id": row.id, "action_type": row.action_type, "payload": row.payload_json,
        "status": row.status, "result": row.result_json, "created_at": row.created_at.isoformat(),
        "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
    }


class IntentIn(BaseModel):
    action_type: str = Field(min_length=1, max_length=40)
    payload: dict = Field(default_factory=dict)


@router.post("/dispatch")
async def dispatch(data: IntentIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    try:
        return await dispatch_intent(db, user=user, action_type=data.action_type, payload=data.payload)
    except VoiceAgentError as exc:
        raise HTTPException(422, str(exc)) from exc


class CommandIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@router.post("/command")
async def command(data: CommandIn, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    try:
        return await run_voice_command(db, user=user, text=data.text)
    except VoiceCommandError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/pending", response_model=list[PendingActionOut])
async def list_pending(user: User = Depends(current_user), db: AsyncSession = Depends(db_session), limit: int = Query(default=50, ge=1, le=200)):
    query = select(PendingAction).where(PendingAction.status == "pending")
    query = query.where(PendingAction.user_id == user.id)
    rows = (await db.scalars(query.order_by(PendingAction.created_at.desc()).limit(limit))).all()
    return [pending_payload(row) for row in rows]


@router.get("/pending/{pending_id}", response_model=PendingActionOut)
async def get_pending(pending_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    row = await db.get(PendingAction, pending_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Pending action not found")
    return pending_payload(row)


@router.post("/pending/{pending_id}/approve", response_model=PendingActionOut)
async def approve(pending_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    try:
        row = await approve_pending_action(db, pending_id, actor=user)
    except VoiceAgentError as exc:
        status = 404 if "not found" in str(exc).lower() else 409
        raise HTTPException(status, str(exc)) from exc
    return pending_payload(row)


@router.post("/pending/{pending_id}/decline", response_model=PendingActionOut)
async def decline(pending_id: str, user: User = Depends(current_user), db: AsyncSession = Depends(db_session)):
    try:
        row = await decline_pending_action(db, pending_id, actor=user)
    except VoiceAgentError as exc:
        status = 404 if "not found" in str(exc).lower() else 409
        raise HTTPException(status, str(exc)) from exc
    return pending_payload(row)


# ---- Groq relay for the local voice helper ----------------------------------
# The helper (voice-agent/forge_voice.py) runs on the rep's own PC, often behind
# a VPN whose datacenter addresses Groq's Cloudflare edge refuses with 403.
# This server is not behind that VPN, so the helper sends speech-to-text and
# intent requests here with the rep's own session and the server calls Groq.
GROQ_BASE = "https://api.groq.com/openai/v1"
GROQ_UA = "forge-crm-backend/1"


def _groq_key() -> str:
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if not key:
        raise HTTPException(503, "GROQ_API_KEY is not set on the server")
    return key


def _groq_post(key: str, path: str, data: bytes, content_type: str) -> dict:
    request = Request(f"{GROQ_BASE}{path}", data=data, method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": content_type, "User-Agent": GROQ_UA})
    try:
        with urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300] if exc.fp else str(exc)
        raise HTTPException(502, f"Groq request failed ({exc.code}): {detail}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise HTTPException(502, "Groq is unavailable") from exc


def _whisper(key: str, wav: bytes, prompt: str) -> str:
    boundary = uuid.uuid4().hex
    body = io.BytesIO()
    fields = {"model": "whisper-large-v3-turbo", "response_format": "json", "language": "en"}
    if prompt:
        fields["prompt"] = prompt
    for name, value in fields.items():
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
               "Content-Type: audio/wav\r\n\r\n".encode())
    body.write(wav)
    body.write(f"\r\n--{boundary}--\r\n".encode())
    result = _groq_post(key, "/audio/transcriptions", body.getvalue(), f"multipart/form-data; boundary={boundary}")
    return str(result.get("text", "")).strip()


class TranscribeIn(BaseModel):
    audio_wav_b64: str = Field(min_length=1, max_length=4_000_000)
    prompt: str = Field(default="", max_length=500)


@router.post("/groq/transcribe", response_model=TranscriptOut)
async def groq_transcribe(data: TranscribeIn, user: User = Depends(current_user)):
    try:
        wav = base64.b64decode(data.audio_wav_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(422, "audio_wav_b64 is not valid base64") from exc
    return {"text": await run_in_threadpool(_whisper, _groq_key(), wav, data.prompt)}


class ChatIn(BaseModel):
    messages: list[dict] = Field(min_length=1, max_length=20)
    tools: list[dict] = Field(default_factory=list, max_length=20)
    tool_choice: str = Field(default="auto", max_length=20)
    temperature: float = Field(default=0, ge=0, le=1)


@router.post("/groq/chat", response_model=GroqChatOut)
async def groq_chat(data: ChatIn, user: User = Depends(current_user)):
    payload: dict = {"model": os.environ.get("GROQ_INTENT_MODEL", "openai/gpt-oss-120b"),
                     "messages": data.messages, "temperature": data.temperature}
    if data.tools:
        payload["tools"], payload["tool_choice"] = data.tools, data.tool_choice
    result = await run_in_threadpool(_groq_post, _groq_key(), "/chat/completions",
                                     json.dumps(payload).encode(), "application/json")
    try:
        return {"message": result["choices"][0]["message"]}
    except (KeyError, IndexError, TypeError) as exc:
        raise HTTPException(502, "Groq returned an unexpected response shape") from exc
