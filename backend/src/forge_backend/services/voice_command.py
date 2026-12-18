"""Voice command intent parsing (CRM 10 roadmap item): turns one line of
free text -- a browser's Web Speech API transcript -- into a structured
{action_type, payload} intent via Groq, then runs it through the existing
voice_agent dispatcher. No audio handling here; see voice_agent.py's module
docstring for what that module is (and is not) responsible for.
"""
from __future__ import annotations

import json
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from forge_backend.models import User
from forge_backend.services.key_pool_manager import NoAvailableKeyError, get_active_key, report_failure, report_success
from forge_backend.services.voice_agent import TOOL_REGISTRY, VoiceAgentError, authorize_voice_member, dispatch_intent, resolve_lead

__all__ = ["VoiceCommandError", "run_voice_command"]


class VoiceCommandError(RuntimeError):
    pass


SYSTEM_PROMPT = """You are the voice command parser for a sales CRM. Turn one \
spoken sentence from a sales rep into exactly one JSON object describing a \
CRM action -- nothing else, no prose, no markdown fences.

Output shape: {"action_type": "<one of the names below>", "payload": {...}}

Available actions:
- search_leads {"query": str} -- find leads by name/company.
- get_lead_summary {"lead_id": str} -- only when the rep already gave an exact lead id.
- add_note {"contact_name": str, "text": str} -- log a note on a lead.
- update_lead_status {"contact_name": str, "status": str} -- status is one of: new, attempted, engaging, contract, closed, ignore.
- send_sms {"contact_name": str, "message": str} -- text a lead.
- place_call {"contact_name": str} -- call a lead.
- send_whatsapp {"contact_name": str, "message": str} -- WhatsApp a lead.
- start_cascade {"contact_name": str} -- run the full call/text/WhatsApp/email outreach sequence on a lead.

Rules:
- "contact_name" is whatever name/company the rep said, verbatim (e.g. "Mr. Johnson", "Acme Corp") -- never invent one.
- For send_sms/send_whatsapp, write "message" as a short, natural first-person text in the rep's voice, from what they said. "tell him I'll call him soon" becomes something like "Hey, I'll give you a call soon!" -- not a verbatim transcript of the command.
- If the sentence doesn't match any action or is missing what it needs (e.g. no name), respond with {"action_type": "unknown", "payload": {"reason": "<short reason>"}}.
- Respond with the JSON object only.
"""


def _call_groq(api_key: str, text: str) -> dict:
    body = json.dumps({
        "model": "openai/gpt-oss-120b",
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": text}],
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
    }).encode()
    request = Request(
        "https://api.groq.com/openai/v1/chat/completions", data=body, method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise VoiceCommandError(f"Groq request failed ({exc.code})") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise VoiceCommandError("Groq is unavailable") from exc
    try:
        content = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise VoiceCommandError("Groq returned an unexpected response shape") from exc
    try:
        parsed = json.loads(content)
    except (json.JSONDecodeError, TypeError) as exc:
        raise VoiceCommandError("Groq returned non-JSON output") from exc
    if not isinstance(parsed, dict) or "action_type" not in parsed:
        raise VoiceCommandError("Groq returned an unexpected intent shape")
    return parsed


async def parse_intent(db: AsyncSession, text: str, *, provider: str = "groq", moment: datetime | None = None) -> dict:
    try:
        key = await get_active_key(db, provider, moment=moment)
    except NoAvailableKeyError as exc:
        raise VoiceCommandError(str(exc)) from exc
    if provider != "groq":
        raise VoiceCommandError(f"Unsupported provider: {provider}")
    try:
        parsed = await run_in_threadpool(_call_groq, key.secret, text)
    except VoiceCommandError as exc:
        await report_failure(db, key.id, exc, moment=moment)
        raise
    await report_success(db, key.id, moment=moment)
    return parsed


async def _describe_pending(db: AsyncSession, user: User, action_type: str, payload: dict) -> str:
    """A read-only, human/spoken preview of a pending action -- never sends
    anything, just looks up the lead so the confirmation prompt names who
    is about to be contacted."""
    try:
        lead = await resolve_lead(db, user, payload)
    except VoiceAgentError as exc:
        return str(exc)
    who = lead.contact_name or lead.company_name or "this lead"
    message = payload.get("message", "")
    if action_type == "place_call":
        return f"Ready to call {who}. Say confirm to place the call."
    if action_type == "send_sms":
        return f'Ready to text {who}: "{message}" Say confirm to send.'
    if action_type == "send_whatsapp":
        return f'Ready to WhatsApp {who}: "{message}" Say confirm to send.'
    if action_type == "start_cascade":
        return f"Ready to start the full outreach cascade for {who}. Say confirm to start."
    return "Say confirm to proceed."


def _describe_result(action_type: str, result: dict) -> str:
    if action_type == "search_leads":
        leads = result.get("leads", [])
        if not leads:
            return "No leads matched."
        names = ", ".join(lead.get("company_name") or lead.get("contact_name") or "unnamed" for lead in leads[:5])
        return f"Found {len(leads)}: {names}."
    if action_type == "get_lead_summary":
        return f"{result.get('company_name', 'This lead')}, status {result.get('status', 'unknown')}."
    if action_type == "add_note":
        return "Note added."
    if action_type == "update_lead_status":
        return f"Status updated to {result.get('status')}."
    return "Done."


async def run_voice_command(db: AsyncSession, *, user: User, text: str, moment: datetime | None = None) -> dict:
    text = text.strip()
    if not text:
        raise VoiceCommandError("Say a command.")
    try:
        user = await authorize_voice_member(db, user.id)
    except VoiceAgentError as exc:
        raise VoiceCommandError(str(exc)) from exc
    intent = await parse_intent(db, text, moment=moment)
    action_type = str(intent.get("action_type", "unknown"))
    payload = intent.get("payload")
    payload = payload if isinstance(payload, dict) else {}

    if action_type == "unknown" or action_type not in TOOL_REGISTRY:
        reason = payload.get("reason") if isinstance(payload, dict) else None
        return {"reply": reason or "Sorry, I didn't catch a command in that.", "action_type": "unknown", "payload": payload, "executed": False}

    try:
        outcome = await dispatch_intent(db, user=user, action_type=action_type, payload=payload, moment=moment)
    except VoiceAgentError as exc:
        return {"reply": str(exc), "action_type": action_type, "payload": payload, "executed": False, "error": True}

    if outcome["executed"]:
        reply = _describe_result(action_type, outcome["result"])
    else:
        reply = await _describe_pending(db, user, action_type, payload)
    return {"reply": reply, "action_type": action_type, "payload": payload, **outcome}
