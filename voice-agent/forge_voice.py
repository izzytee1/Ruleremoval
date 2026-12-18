"""Forge voice helper: the local audio half of the CRM voice agent.

The backend's voice agent (backend/.../services/voice_agent.py) starts one
step after speech has become a structured intent. This process is that
missing step, running on the user's own PC with their own mic and speakers:

  wake word  "Hey Baby" -- every short utterance is transcribed LOCALLY with
             faster-whisper tiny.en and checked for the phrase; nothing
             leaves the PC until the wake phrase is heard.
  speech     Groq Whisper (whisper-large-v3-turbo) for the command itself,
             falling back to local faster-whisper base.en when Groq is
             unreachable or no key is set.
  intent     Groq Llama 3.3 tool-calling over the CRM's actions, falling back
             to a small keyword parser.
  voice      edge-tts (soft female neural voice), played locally.

No Google service is used anywhere.

A CRM frontend can connect to this helper on
http://127.0.0.1:8796: it receives intents over server-sent events and runs
them against the CRM API with the signed-in user's own session, so this
process never holds a CRM login. It posts back text to speak, and asks for a
spoken yes/no before anything reaches a lead.

Run: START-VOICE-AGENT.cmd (creates .venv, installs requirements.txt, reads
.env for GROQ_API_KEY).
"""
from __future__ import annotations

import asyncio
import base64
import io
import hmac
import json
import os
import queue
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
import wave
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import sounddevice as sd

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
import warnings
warnings.filterwarnings("ignore", module="huggingface_hub")

HERE = Path(__file__).resolve().parent


def load_env() -> None:
    profile = HERE.parents[1] / ".instance" / "profile.json"
    if profile.exists() and json.loads(profile.read_text(encoding="utf-8"))["id"] != os.environ.get("IPHONELINK_INSTANCE_ID"):
        raise RuntimeError("Use tools/instance.py run voice for this initialized installation")
    if os.environ.get("IPHONELINK_INSTANCE_ID"):
        return  # isolated launcher supplies all settings; never import a legacy key
    env = HERE / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
VOICE_NAME = os.environ.get("FORGE_VOICE", "en-US-AvaNeural")
VOICE_RATE = os.environ.get("FORGE_VOICE_RATE", "-6%")
VOICE_PITCH = os.environ.get("FORGE_VOICE_PITCH", "-2Hz")
PORT = int(os.environ.get("FORGE_VOICE_PORT", "8796"))
HOTKEY_F8 = os.environ.get("FORGE_VOICE_HOTKEY", "1") != "0"

RATE = 16000
BLOCK = 1280                      # 80 ms
PRE_ROLL = 5                      # blocks kept before speech starts (~0.4 s)
WAKE_SILENCE = 1.0                # s of quiet that ends a wake-check utterance
COMMAND_SILENCE = 1.2             # s of quiet that ends a command
COMMAND_WAIT = 6.0                # s to start talking after "Hey Baby" / a question
MAX_UTTERANCE = 20.0
MANUAL_MAX = 30.0
MANUAL_SILENCE = 1.5             # s of quiet that ends a click-to-talk command
MANUAL_NO_SPEECH = 8.0           # s after a click with no speech before giving up

WAKE_RE = re.compile(r"^\W*(?:\w+\W+)?(?:hey|hi|hay|heh|eh|a|okay|ok)\W+(?:baby|babe|bae|bebe|beby)\b\W*", re.I)

GROQ_BASE = "https://api.groq.com/openai/v1"
GROQ_INTENT_MODEL = os.environ.get("GROQ_INTENT_MODEL", "openai/gpt-oss-120b")

# The CRM page hands the helper its signed-in session (POST /session), so Groq
# calls can go through the CRM backend. That works behind a VPN whose addresses
# Groq's edge blocks; direct Groq (GROQ_API_KEY) and local whisper are fallbacks.
CRM_ORIGINS = {o.strip() for o in os.environ.get(
    "FORGE_CRM_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()}
crm_session = {"token": "", "api": "", "client_id": "", "organization_id": ""}
session_lock = threading.Lock()


def relay(path: str, body: dict) -> dict:
    with session_lock:
        session = dict(crm_session)
    req = urllib.request.Request(f"{session['api']}/voice-agent/groq/{path}", data=json.dumps(body).encode(),
                                 method="POST", headers={"Content-Type": "application/json", "User-Agent": "forge-voice/1",
                                                         **({"Authorization": f"Bearer {session['token']}"} if session["token"] else {}),
                                                         **({"X-Organization-ID": session["organization_id"]} if session["organization_id"] else {})})
    with urllib.request.urlopen(req, timeout=45) as res:
        return json.loads(res.read())


def log(*parts) -> None:
    print(time.strftime("%H:%M:%S"), *parts, flush=True)


# ---- Events to the CRM page (server-sent events) ---------------------------
class Hub:
    def __init__(self) -> None:
        self.clients: set[queue.Queue] = set()
        self.lock = threading.Lock()

    def add(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self.lock:
            self.clients.add(q)
        return q

    def remove(self, q: queue.Queue) -> None:
        with self.lock:
            self.clients.discard(q)

    @property
    def connected(self) -> bool:
        with self.lock:
            return bool(self.clients)

    def send(self, event: dict) -> None:
        with self.lock:
            for q in self.clients:
                q.put(event)


hub = Hub()


# ---- Speech to text ---------------------------------------------------------
_models: dict[str, object] = {}
_model_lock = threading.Lock()


def local_model(name: str):
    with _model_lock:
        if name not in _models:
            from faster_whisper import WhisperModel
            log(f"loading local whisper {name}...")
            _models[name] = WhisperModel(name, device="cpu", compute_type="int8")
        return _models[name]


def boost(audio: np.ndarray) -> np.ndarray:
    """Headset mics often come in far below full scale; whisper returns '' on
    quiet clips. Peak-normalise, capped so pure room noise isn't blown up."""
    if not len(audio):
        return audio
    peak = float(np.max(np.abs(audio.astype(np.int32))))
    if peak < 1:
        return audio
    gain = min(29000.0 / peak, 20.0)
    return np.clip(audio.astype(np.float32) * gain, -32768, 32767).astype(np.int16)


def local_transcribe(audio: np.ndarray, model: str = "base.en") -> str:
    samples = boost(audio).astype(np.float32) / 32768.0
    segments, _ = local_model(model).transcribe(samples, beam_size=1, language="en", vad_filter=False,
                                                condition_on_previous_text=False)
    return " ".join(seg.text for seg in segments).strip()


def wav_bytes(audio: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(audio.astype(np.int16).tobytes())
    return buf.getvalue()


def groq_transcribe(audio: np.ndarray) -> str:
    boundary = uuid.uuid4().hex
    fields = {"model": "whisper-large-v3-turbo", "response_format": "json", "language": "en",
              "prompt": "Forge CRM voice command: text, call, email, note, lead."}
    body = io.BytesIO()
    for key, value in fields.items():
        body.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode())
    body.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"speech.wav\"\r\n"
               "Content-Type: audio/wav\r\n\r\n".encode())
    body.write(wav_bytes(boost(audio)))
    body.write(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"{GROQ_BASE}/audio/transcriptions", data=body.getvalue(), method="POST", headers={
        "Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": f"multipart/form-data; boundary={boundary}",
        "User-Agent": "forge-voice/1"})
    with urllib.request.urlopen(req, timeout=20) as res:
        return str(json.loads(res.read()).get("text", "")).strip()


def transcribe(audio: np.ndarray) -> str:
    if crm_session["api"]:
        try:
            wav = base64.b64encode(wav_bytes(boost(audio))).decode()
            return str(relay("transcribe", {"audio_wav_b64": wav, "prompt": "Forge CRM voice command: text, call, email, note, lead."}).get("text", "")).strip()
        except Exception as exc:
            log(f"[relay stt] {exc} -- trying Groq directly")
    if GROQ_API_KEY:
        try:
            return groq_transcribe(audio)
        except Exception as exc:  # network down, key revoked, rate limit
            log(f"[groq stt] {exc} -- using local whisper")
    return local_transcribe(audio)


# ---- Intent -----------------------------------------------------------------
def tool(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": {k: {"type": "string", "description": v} for k, v in props.items()},
        "required": required}}}


LEAD = "Lead's contact or company name as spoken. Leave empty for 'this lead', 'him', 'her' or when no name is said."
TOOLS = [
    tool("search_leads", "Search the CRM's leads by name or company.", {"query": "Name or company to search for"}, ["query"]),
    tool("open_lead", "Pull up / open / show a lead on screen and summarise it.", {"lead_name": LEAD}, []),
    tool("add_note", "Add a note to a lead's record.", {"lead_name": LEAD, "text": "The note, cleanly punctuated"}, ["text"]),
    tool("send_text", "Send an SMS text message to a lead.", {"lead_name": LEAD, "phone": "Phone number if one was spoken", "message": "The text message, cleanly punctuated"}, ["message"]),
    tool("send_whatsapp", "Send a WhatsApp message to a lead.", {"lead_name": LEAD, "message": "The message, cleanly punctuated"}, ["message"]),
    tool("make_call", "Place a phone call to a lead, optionally using a spoken number.", {"lead_name": LEAD, "phone": "Phone number if one was spoken"}, []),
    tool("start_cascade", "Start the configured follow-up cascade for a lead.", {"lead_name": LEAD}, []),
    tool("send_email", "Email a lead.", {"lead_name": LEAD, "subject": "Short subject line", "body": "Full email body, cleanly punctuated"}, ["body"]),
    tool("insert_text", "Type dictated words into the text box the user is working in.", {"dictated_text": "The dictation, cleanly punctuated"}, ["dictated_text"]),
    tool("play_youtube", "Play a song or video on YouTube.", {"query": "Song or video"}, ["query"]),
]
SYSTEM = (
    "You are the voice assistant inside Forge CRM, a sales CRM. Route every spoken command to exactly one tool.\n"
    "1. Direct commands ('text John saying I'm running late', 'WhatsApp Jane saying hello', 'start cascade for Acme', "
    "'call Sarah', 'pull up Acme', 'note: he wants a call Tuesday', 'email Mike about the offer', "
    "'play Hotel California') call the matching tool.\n"
    "2. Plain sentences that are not a command are dictation: call insert_text.\n"
    "3. Only answer in plain text for a direct general question. Keep answers to one short sentence.\n"
    "Never invent names, numbers or content that was not spoken."
)


def groq_intent(text: str) -> dict | None:
    payload = {"model": GROQ_INTENT_MODEL, "temperature": 0, "tools": TOOLS, "tool_choice": "auto",
               "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}]}
    req = urllib.request.Request(f"{GROQ_BASE}/chat/completions", data=json.dumps(payload).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json",
                                          "User-Agent": "forge-voice/1"})
    if crm_session["api"]:
        try:
            message = relay("chat", {"messages": payload["messages"], "tools": TOOLS, "tool_choice": "auto", "temperature": 0})["message"]
        except Exception as exc:
            if not GROQ_API_KEY:
                raise
            log(f"[relay intent] {exc} -- trying Groq directly")
            with urllib.request.urlopen(req, timeout=20) as res:
                message = json.loads(res.read())["choices"][0]["message"]
    else:
        with urllib.request.urlopen(req, timeout=20) as res:
            message = json.loads(res.read())["choices"][0]["message"]
    calls = message.get("tool_calls") or []
    if calls:
        fn = calls[0]["function"]
        return {"tool": fn["name"], "args": json.loads(fn.get("arguments") or "{}")}
    return {"tool": "answer", "args": {"text": (message.get("content") or "").strip()}}


def keyword_intent(text: str) -> dict:
    """Offline fallback when Groq can't be reached."""
    t = text.strip().rstrip(".!?")
    patterns = [
        (r"^(?:send )?(?:a )?whats?app(?: message)?(?: to)? (?P<lead>.+?) (?:saying|that says|that|say) (?P<message>.+)$", "send_whatsapp"),
        (r"^(?:send )?(?:a )?(?:text|sms|message)(?: to)? (?P<lead>.+?) (?:saying|that says|that|say) (?P<message>.+)$", "send_text"),
        (r"^(?:start|run|launch) (?:the )?cascade(?: for| on)? (?P<lead>.+)$", "start_cascade"),
        (r"^(?:send )?(?:an )?e-?mail(?: to)? (?P<lead>.+?) (?:saying|that says|that|about) (?P<body>.+)$", "send_email"),
        (r"^(?:add )?(?:a )?note(?: to| for| on)? (?P<lead>.+?) (?:saying|that says|that) (?P<text>.+)$", "add_note"),
        (r"^(?:add )?(?:a )?note[:,]? (?P<text>.+)$", "add_note"),
        (r"^(?:call|dial|phone|ring) (?P<lead>.+)$", "make_call"),
        (r"^(?:search|find|look up|lookup|search for) (?:leads? )?(?:for |named )?(?P<query>.+)$", "search_leads"),
        (r"^(?:open|pull up|show(?: me)?|bring up|summari[sz]e|tell me about) (?P<lead>.+)$", "open_lead"),
        (r"^play (?P<query>.+?)(?: on youtube)?$", "play_youtube"),
    ]
    for pattern, name in patterns:
        m = re.match(pattern, t, re.I)
        if not m:
            continue
        g = {k: v for k, v in m.groupdict().items() if v}
        lead = g.pop("lead", "")
        if re.fullmatch(r"(?:this|the) (?:lead|contact|client)|him|her|them", lead, re.I):
            lead = ""
        digits = re.sub(r"\D", "", lead)
        args = dict(g)
        if len(digits) >= 7:
            args["phone"] = digits
        elif lead:
            args["lead_name"] = lead
        if name == "send_email":
            args.setdefault("subject", "")
        return {"tool": name, "args": args}
    return {"tool": "insert_text", "args": {"dictated_text": text.strip()}}


def understand(text: str) -> dict:
    if GROQ_API_KEY or crm_session["api"]:
        try:
            intent = groq_intent(text)
            if intent:
                return intent
        except Exception as exc:
            log(f"[groq intent] {exc} -- using keyword parser")
    return keyword_intent(text)


# ---- Voice out ----------------------------------------------------------------
speaking = threading.Event()
speaking_since = 0.0
last_block_at = time.time()
_speak_lock = threading.Lock()


def speak(text: str) -> None:
    text = (text or "").strip()
    if not text:
        return
    import edge_tts
    import miniaudio

    async def synth() -> bytes:
        out = bytearray()
        async for chunk in edge_tts.Communicate(text, VOICE_NAME, rate=VOICE_RATE, pitch=VOICE_PITCH).stream():
            if chunk["type"] == "audio":
                out.extend(chunk["data"])
        return bytes(out)

    with _speak_lock:
        try:
            mp3 = asyncio.run(synth())
            pcm = miniaudio.decode(mp3, output_format=miniaudio.sampleFormat.SIGNED16, nchannels=1, sample_rate=24000)
            audio = np.frombuffer(pcm.samples, dtype=np.int16)
        except Exception as exc:
            log(f"[tts] {exc}")
            return
        global speaking_since
        speaking_since = time.time()
        speaking.set()
        hub.send({"type": "state", "state": "speaking"})
        try:
            sd.play(audio, 24000, blocking=True)
        finally:
            time.sleep(0.25)       # let the room echo die before listening again
            speaking.clear()
            hub.send({"type": "state", "state": ear.state})


def chime() -> None:
    t = np.arange(int(24000 * 0.12)) / 24000
    tone = np.concatenate([np.sin(2 * np.pi * 880 * t), np.sin(2 * np.pi * 1320 * t)])
    env = np.minimum(1, np.linspace(0, 12, tone.size)) * np.linspace(1, 0.2, tone.size)
    global speaking_since
    speaking_since = time.time()
    speaking.set()
    try:
        sd.play((tone * env * 0.18 * 32767).astype(np.int16), 24000, blocking=True)
    finally:
        speaking.clear()


# ---- Local tools (everything CRM-related runs in the page) -------------------
def play_youtube(query: str) -> str:
    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(query)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US"})
        with urllib.request.urlopen(req, timeout=10) as res:
            m = re.search(r'"videoId":"([\w-]{11})"', res.read().decode("utf-8", "ignore"))
        if m:
            url = f"https://www.youtube.com/watch?v={m.group(1)}"
    except Exception as exc:
        log(f"[youtube] {exc}")
    webbrowser.open(url)
    return f"Playing {query}."


# ---- The ear: continuous mic, wake word, command capture ---------------------
class Ear:
    """One mic stream. States: idle (checking utterances for the wake phrase),
    command (capturing one utterance, ends on silence), manual (click/F8 to
    start, click/F8 again to stop), busy (thinking)."""

    def __init__(self) -> None:
        self.state = "idle"
        self.armed = True
        self.purpose = "command"       # command | answer
        self.source = "wake"           # wake | page | hotkey
        self.lock = threading.Lock()
        self.work: queue.Queue = queue.Queue()
        self.generation = 0
        self.floor = 150.0
        self.reset()

    def reset(self) -> None:
        self.buf: list[np.ndarray] = []
        self.pre: list[np.ndarray] = []
        self.in_speech = False
        self.quiet = 0.0
        self.started = time.time()

    def set_state(self, state: str) -> None:
        self.state = state
        hub.send({"type": "state", "state": state, "armed": self.armed})

    def listen(self, purpose: str = "command", source: str = "page", manual: bool = False) -> None:
        with self.lock:
            if manual and self.state == "manual":
                self._finish()
                return
            self.generation += 1
            self.purpose, self.source = purpose, source
            self.reset()
            self.set_state("manual" if manual else "command")

    def cancel(self) -> None:
        with self.lock:
            self.generation += 1
            self.reset()
            self.set_state("idle")

    def _finish(self) -> None:
        audio = np.concatenate(self.buf) if self.buf else np.zeros(0, np.int16)
        mode, purpose, source = self.state, self.purpose, self.source
        self.reset()
        self.set_state("busy")
        self.work.put((self.generation, mode, purpose, source, audio))

    def feed(self, block: np.ndarray) -> None:
        if speaking.is_set():
            if time.time() - speaking_since < 30:
                return
            log("[mic] speaking flag stuck -- clearing")
            speaking.clear()
        global last_block_at
        last_block_at = time.time()
        rms = float(np.sqrt(np.mean(block.astype(np.float32) ** 2)))
        loud = rms > max(170.0, self.floor * 3.0)
        dt = BLOCK / RATE
        with self.lock:
            state = self.state
            if state == "busy" or (state == "idle" and not self.armed):
                return
            if not loud and not self.in_speech:
                self.floor = self.floor * 0.97 + rms * 0.03
            if state == "manual":
                # Click-to-talk also ends on its own: ~1.5 s after you stop
                # talking, or 8 s with no speech at all. A second click still
                # sends immediately.
                self.buf.append(block)
                elapsed = time.time() - self.started
                if loud:
                    self.in_speech, self.quiet = True, 0.0
                elif self.in_speech:
                    self.quiet += dt
                if (self.in_speech and self.quiet >= MANUAL_SILENCE) or elapsed > MANUAL_MAX:
                    self._finish()
                elif not self.in_speech and elapsed > MANUAL_NO_SPEECH:
                    log("[mic] no speech after click -- back to idle")
                    self.reset(); self.set_state("idle")
                return
            if not self.in_speech:
                self.pre = (self.pre + [block])[-PRE_ROLL:]
                if loud:
                    log(f"[vad] speech start rms={rms:.0f} floor={self.floor:.0f} state={state}")
                    self.in_speech, self.buf, self.quiet = True, list(self.pre), 0.0
                elif state == "command" and time.time() - self.started > COMMAND_WAIT:
                    self.reset(); self.set_state("idle")
                return
            self.buf.append(block)
            self.quiet = 0.0 if loud else self.quiet + dt
            limit = WAKE_SILENCE if state == "idle" else COMMAND_SILENCE
            length = len(self.buf) * dt
            if self.quiet >= limit or length >= MAX_UTTERANCE:
                if state == "idle":
                    audio = np.concatenate(self.buf)
                    self.reset()
                    if len(audio) >= RATE * 0.5:
                        self.work.put((self.generation, "wake", "command", "wake", audio))
                else:
                    self._finish()

    # ---- worker: everything slow happens off the audio callback -------------
    def run_worker(self) -> None:
        while True:
            generation, mode, purpose, source, audio = self.work.get()
            try:
                if generation != self.generation:
                    continue
                if mode == "wake":
                    self.check_wake(audio, generation)
                else:
                    self.handle(purpose, source, audio, generation)
            except Exception as exc:
                if generation == self.generation:
                    log(f"[worker] {exc!r}")
                    hub.send({"type": "error", "text": str(exc)})
            finally:
                with self.lock:
                    if generation == self.generation and self.state == "busy":
                        self.set_state("idle")

    def check_wake(self, audio: np.ndarray, generation: int) -> None:
        if self.state != "idle":
            return
        heard = local_transcribe(audio, "tiny.en")
        if generation != self.generation:
            return
        log(f"[wake-check] processed local audio ({len(audio)/RATE:.2f}s)")
        m = WAKE_RE.match(heard)
        if not m:
            return
        rest = heard[m.end():].strip()
        log("wake phrase detected")
        if len(rest.split()) >= 2:
            # "Hey Baby, text Sarah saying ..." in one breath: re-hear it properly.
            with self.lock:
                self.set_state("busy")
            full = transcribe(audio)
            if generation != self.generation:
                return
            fm = WAKE_RE.match(full)
            command = full[fm.end():].strip() if fm else rest
            self.dispatch(command, "wake", generation)
            return
        hub.send({"type": "wake"})
        chime()
        self.listen("command", "wake")

    def handle(self, purpose: str, source: str, audio: np.ndarray, generation: int) -> None:
        if len(audio) < RATE * 0.4:
            return
        text = transcribe(audio)
        if generation != self.generation:
            return
        text = WAKE_RE.sub("", text, count=1).strip()
        log(f"speech recognized ({purpose})")
        if not text:
            return
        if purpose == "answer":
            hub.send({"type": "answer", "text": text})
            return
        self.dispatch(text, source, generation)

    def dispatch(self, text: str, source: str, generation: int) -> None:
        if generation != self.generation:
            return
        hub.send({"type": "heard", "text": text})
        intent = understand(text)
        if generation != self.generation:
            return
        name, args = intent["tool"], intent.get("args") or {}
        log(f"intent: {name}")
        if name == "answer":
            speak(args.get("text") or "Sorry, I didn't catch that.")
            return
        if name == "play_youtube":
            reply = play_youtube(args.get("query") or text)
            hub.send({"type": "done", "text": reply})
            speak(reply)
            return
        if not hub.connected:
            speak("Open Forge CRM in your browser first.")
            return
        with session_lock:
            if generation != self.generation:
                return
            client_id = crm_session["client_id"]
            hub.send({"type": "intent", "id": uuid.uuid4().hex, "tool": name, "args": args, "text": text, "source": source, "client_id": client_id})


ear = Ear()


def audio_loop() -> None:
    def callback(indata, frames, _time, status):
        ear.feed(indata[:, 0].copy())
    while True:
        try:
            with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK, callback=callback):
                log(f"mic open: {sd.query_devices(kind='input')['name']}")
                hub.send({"type": "state", "state": ear.state, "armed": ear.armed})
                opened = time.time()
                while True:
                    time.sleep(1)
                    if time.time() - max(last_block_at, opened) > 5:
                        log("[mic] no audio for 5 s -- reopening the microphone")
                        break
        except Exception as exc:
            log(f"[mic] {exc} -- retrying in 3 s")
            hub.send({"type": "error", "text": f"Microphone: {exc}"})
            time.sleep(3)


def hotkey_loop() -> None:
    """F8 anywhere in Windows: press to talk, press again to send (RegisterHotKey,
    so only F8 itself is ever seen -- no keyboard hook)."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    if not user32.RegisterHotKey(None, 1, 0x4000, 0x77):   # MOD_NOREPEAT, VK_F8
        log("[hotkey] F8 is taken by another program; use the CRM mic button")
        return
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        if msg.message == 0x0312:                           # WM_HOTKEY
            ear.listen("command", "hotkey", manual=True)


# ---- HTTP: the CRM page's link to this helper ---------------------------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def cors(self) -> None:
        origin = self.headers.get("Origin")
        if origin in CRM_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def reply(self, code: int = 200, body: dict | None = None) -> None:
        data = json.dumps(body or {"ok": True}).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed_origin(self) -> bool:
        return not self.headers.get("Origin") or self.headers["Origin"] in CRM_ORIGINS

    def do_OPTIONS(self) -> None:
        if not self.allowed_origin():
            return self.reply(403, {"error": "origin not allowed"})
        self.send_response(204)
        self.cors()
        self.end_headers()

    def do_GET(self) -> None:
        if not self.allowed_origin():
            return self.reply(403, {"error": "origin not allowed"})
        if self.path.startswith("/status"):
            return self.reply(200, {"ok": True, "state": ear.state, "armed": ear.armed, "voice": VOICE_NAME,
                                    "stt": "groq" if GROQ_API_KEY else "local", "relay": bool(crm_session["api"]), "wake": "Hey Baby"})
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != "/events":
            return self.reply(404, {"error": "not found"})
        client_id = urllib.parse.parse_qs(parsed.query).get("client_id", [""])[0]
        def current_client():
            return bool(client_id) and hmac.compare_digest(client_id.encode(), crm_session["client_id"].encode())
        with session_lock:
            if not current_client():
                return self.reply(403, {"error": "voice session changed"})
        self.send_response(200)
        self.cors()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        q = hub.add()
        try:
            q.put({"type": "state", "state": ear.state, "armed": ear.armed, "stt": "groq" if GROQ_API_KEY else "local"})
            while True:
                try:
                    event = q.get(timeout=2)
                except queue.Empty:
                    event = None
                with session_lock:
                    if not current_client():
                        break
                if event is None:
                    self.wfile.write(b": ping\n\n")
                else:
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            hub.remove(q)

    def do_POST(self) -> None:
        if self.headers.get("Origin") not in CRM_ORIGINS:
            return self.reply(403, {"error": "origin not allowed"})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "JSON required"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= 16384:
                return self.reply(413, {"error": "request too large"})
            data = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(data, dict):
                raise ValueError("object required")
        except (ValueError, UnicodeError):
            return self.reply(400, {"error": "invalid JSON"})
        if self.path == "/session":
            origin = self.headers.get("Origin") or ""
            api = str(data.get("api_base") or "").rstrip("/")
            client_id = str(data.get("client_id") or "")
            if origin not in CRM_ORIGINS or api != f"{origin}/api/v1" or len(client_id) > 100 or not client_id:
                return self.reply(403, {"error": "origin not allowed"})
            token = str(data.get("token") or "")[:4000]
            with session_lock:
                first = not crm_session["api"]
                if crm_session["client_id"] != client_id:
                    ear.cancel()
                crm_session["token"], crm_session["api"], crm_session["client_id"] = token, api[:300] if token else "", client_id
                crm_session["organization_id"] = str(data.get("organization_id") or "")[:100]
            if first and token:
                log(f"[session] CRM sign-in received from {origin}; Groq goes through {api}")
            return self.reply()
        if self.path == "/session/end":
            with session_lock:
                if not crm_session["client_id"] or data.get("client_id") != crm_session["client_id"]:
                    return self.reply(409, {"error": "voice session changed"})
                ear.armed = False
                ear.cancel()
                crm_session.update(token="", api="", client_id="", organization_id="")
            return self.reply()
        if self.path == "/listen":
            with session_lock:
                if data.get("client_id") != crm_session["client_id"] or not crm_session["client_id"]:
                    return self.reply(409, {"error": "voice session changed"})
                ear.listen(data.get("purpose", "command"), "page", manual=bool(data.get("manual")))
            return self.reply()
        if self.path == "/cancel":
            with session_lock:
                if data.get("client_id") != crm_session["client_id"] or not crm_session["client_id"]:
                    return self.reply(409, {"error": "voice session changed"})
                ear.cancel()
            return self.reply()
        if self.path == "/arm":
            with session_lock:
                if not crm_session["client_id"] or data.get("client_id") != crm_session["client_id"]:
                    return self.reply(409, {"error": "voice session changed"})
                ear.armed = bool(data.get("on", True))
                if not ear.armed:
                    ear.cancel()
                else:
                    ear.set_state(ear.state)
            return self.reply(200, {"armed": ear.armed})
        if self.path == "/speak":
            with session_lock:
                client_id = crm_session["client_id"]
                if not client_id or data.get("client_id") != client_id:
                    return self.reply(409, {"error": "voice session changed"})
            text = str(data.get("text", ""))[:1200]
            then = data.get("then_listen")
            def run():
                speak(text)
                with session_lock:
                    if then and crm_session["client_id"] == client_id:
                        ear.listen(then, "page")
            threading.Thread(target=run, daemon=True).start()
            return self.reply()
        return self.reply(404, {"error": "not found"})


def main() -> None:
    log(f"Forge voice helper on http://127.0.0.1:{PORT}  wake: 'Hey Baby'  voice: {VOICE_NAME}  "
        f"speech-to-text: {'Groq Whisper (local fallback)' if GROQ_API_KEY else 'local faster-whisper (no GROQ_API_KEY)'}")
    threading.Thread(target=lambda: (local_model("tiny.en"), local_model("base.en")), daemon=True).start()
    threading.Thread(target=ear.run_worker, daemon=True).start()
    threading.Thread(target=audio_loop, daemon=True).start()
    if HOTKEY_F8 and os.name == "nt":
        threading.Thread(target=hotkey_loop, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
