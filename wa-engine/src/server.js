import express from "express";
import { randomBytes, timingSafeEqual } from "crypto";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "fs";
import { homedir } from "os";
import path from "path";
import { fileURLToPath } from "url";
const profilePath = fileURLToPath(new URL("../../../.instance/profile.json", import.meta.url));
if (existsSync(profilePath) && JSON.parse(readFileSync(profilePath, "utf8")).id !== process.env.IPHONELINK_INSTANCE_ID) {
  throw new Error("Use tools/instance.py run wa for this initialized installation");
}
import { WhatsAppSession } from "./session.js";
import { startRelay } from "./relay.js";
import { Account, apiBaseFromRelay } from "./account.js";

// same layout convention as phone-engine's %LOCALAPPDATA%\PhoneEngine: a
// private per-user directory holding the bridge token and session state,
// never read by the frontend, only by the CRM backend over localhost.
const DATA_DIR = process.env.WA_ENGINE_DATA_DIR || path.join(homedir(), ".wa-engine");
const TOKEN_FILE = path.join(DATA_DIR, "bridge-token.txt");
const AUTH_DIR = path.join(DATA_DIR, "auth");
const PORT = Number(process.env.WA_ENGINE_PORT || 8766);

mkdirSync(DATA_DIR, { recursive: true });

function loadOrCreateToken() {
  if (existsSync(TOKEN_FILE)) return readFileSync(TOKEN_FILE, "utf8").trim();
  const token = randomBytes(24).toString("hex");
  writeFileSync(TOKEN_FILE, token, { mode: 0o600 });
  return token;
}

const token = loadOrCreateToken();
const session = new WhatsAppSession(AUTH_DIR);
const account = new Account(DATA_DIR, { loginDirectory: process.env.WA_ENGINE_LOGIN_DIR });
// Render can't reach this localhost bridge, so by default we connect out to
// it (like phone-engine does). WA_ENGINE_RELAY_URL=off keeps it local-only.
const RELAY_URL = process.env.WA_ENGINE_RELAY_URL || "off";
const API_BASE = process.env.WA_ENGINE_API_BASE || (RELAY_URL !== "off" ? apiBaseFromRelay(RELAY_URL) : null);
if (API_BASE && process.env.IPHONELINK_INSTANCE_ID && !/^http:\/\/127\.0\.0\.1:\d+\/instance\/[a-f0-9]{24}\/api\/v1$/.test(API_BASE)) throw new Error("Isolated WA engine requires its local CRM API");
if (RELAY_URL !== "off") apiBaseFromRelay(RELAY_URL);
let relay = null;

const app = express();
app.use(express.json());

app.get("/health", (_req, res) => {
  res.json({ ok: true, connected: session.isReady(), hasQr: !!session.qr, instance: process.env.IPHONELINK_INSTANCE_ID || undefined });
});

// Local-only approval and QR page. The browser handles normal CRM authentication.
function localOnly(req, res, next) {
  const host = String(req.headers.host || "");
  if (host !== `127.0.0.1:${PORT}` && host !== `localhost:${PORT}`) return res.status(403).json({ error: "Local access only" });
  const origin = req.headers.origin;
  if (origin && origin !== `http://127.0.0.1:${PORT}` && origin !== `http://localhost:${PORT}`) return res.status(403).json({ error: "Local access only" });
  next();
}

// CRM credentials never leave process memory. Provider data remains account-bound.
let crmSession = null;
let pairing = null;
let pairingTask = null;
let pairingError = "";
function currentCrmSession() {
  if (crmSession && Date.parse(crmSession.expiresAt) <= Date.now()) {
    crmSession = null;
    pairingError = "CRM session expired. Connect again.";
  }
  return crmSession;
}
async function beginPairing() {
  if (!API_BASE || RELAY_URL === "off" || currentCrmSession() || pairingTask) return;
  pairingError = "";
  pairingTask = (async () => {
    pairing = await account.begin(API_BASE);
    console.log(`Approve WhatsApp in your CRM browser. Code: ${pairing.code} ${pairing.url}`);
    const deadline = Date.now() + 300000;
    while (Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 3000));
      const approved = await account.poll(API_BASE, pairing);
      if (approved) { crmSession = approved; startProvider(); relay?.reconnect(); return; }
    }
    throw new Error("CRM approval expired. Connect again.");
  })().catch(err => { pairingError = err.message; }).finally(() => { pairing = null; pairingTask = null; });
}

app.get("/link", localOnly, (_req, res) => {
  res.set("Cache-Control", "no-store").type("html").send(`<!doctype html><meta charset="utf-8"><title>WhatsApp ${PORT}</title>
<style>body{font:15px system-ui,sans-serif;background:#fff;color:#222;display:grid;place-items:center;min-height:100vh;margin:0}main{text-align:center;width:380px}img{width:280px;height:280px;image-rendering:pixelated}p,.muted{color:#666}section{border-top:1px solid #ddd;margin-top:20px;padding-top:16px}button,a{font:inherit;color:#222}.err{color:#b00020}</style>
<main><h2>WhatsApp engine :${PORT}</h2><section><strong>1. Connect your CRM</strong><p id="who"></p><p id="code"></p><a id="approve" target="_blank" rel="noopener noreferrer" hidden>Approve in CRM</a><button id="retry" hidden>Connect again</button><p id="e" class="err"></p></section>
<section><strong>2. Link WhatsApp</strong><p id="s">Loading…</p><img id="q" hidden alt="QR"><p>WhatsApp → Settings → Linked devices → Link a device.</p></section></main>
<script>const $=id=>document.getElementById(id);
$("retry").onclick=async()=>{await fetch("/link/connect",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});t();};
async function t(){try{const d=await (await fetch("/link/state",{cache:"no-store"})).json();
$("who").textContent=d.authorized?"CRM connected: "+(d.account?.name||""):"Waiting for CRM approval";
$("code").textContent=d.pairing?"Code: "+d.pairing.code:"";$("approve").hidden=!d.pairing;if(d.pairing)$("approve").href=d.pairing.url;
$("retry").hidden=d.authorized||d.waiting||d.localOnly;$("e").textContent=d.error||"";
if(!d.authorized&&!d.localOnly){$("q").hidden=true;$("s").textContent="Connect to CRM first";}else if(d.connected){$("q").hidden=true;$("s").textContent="Linked "+(d.me||"");}else if(d.qr){$("q").src=d.qr;$("q").hidden=false;$("s").textContent="Scan this code";}else{$("q").hidden=true;$("s").textContent="Waiting for QR…";}}catch{$("s").textContent="Engine not reachable";}}
t();setInterval(t,2000);</script>`);
});
app.get("/link/state", localOnly, (_req, res) => {
  const localOnlyMode = RELAY_URL === "off";
  const authorized = Boolean(currentCrmSession());
  res.set("Cache-Control", "no-store").json({ authorized, localOnly: localOnlyMode,
    connected: (authorized || localOnlyMode) && session.isReady(),
    qr: (authorized || localOnlyMode) && !session.isReady() ? session.qr : null,
    me: authorized || localOnlyMode ? session.sock?.user?.id?.split(":")[0] || null : null,
    account: authorized ? account.current() : null, waiting: Boolean(pairingTask),
    pairing: pairing ? { code: pairing.code, url: pairing.url } : null, error: pairingError });
});
app.post("/link/connect", localOnly, (req, res) => {
  if (!req.is("application/json")) return res.status(415).json({ error: "JSON only" });
  void beginPairing();
  res.json({ ok: true });
});

const tokenBuffer = Buffer.from(token, "utf8");

function tokensMatch(presented) {
  if (typeof presented !== "string") return false;
  const presentedBuffer = Buffer.from(presented, "utf8");
  // timingSafeEqual throws on a length mismatch rather than just returning
  // false, and requires equal-length buffers — a fixed-length placeholder
  // comparison first keeps this branch constant-time relative to token
  // content (the token's own length never changes across restarts, so
  // this reveals nothing an attacker doesn't already know).
  if (presentedBuffer.length !== tokenBuffer.length) {
    timingSafeEqual(tokenBuffer, tokenBuffer);
    return false;
  }
  return timingSafeEqual(presentedBuffer, tokenBuffer);
}

function requireToken(req, res, next) {
  if (!tokensMatch(req.header("X-WA-Engine-Token"))) return res.status(401).json({ error: "Invalid or missing token" });
  next();
}
app.use(requireToken);

app.get("/qr", (_req, res) => {
  if (session.isReady()) return res.json({ linked: true });
  if (!session.qr) return res.json({ linked: false, qr: null });
  res.json({ linked: false, qr: session.qr });
});

app.post("/logout", async (_req, res) => {
  try {
    await session.logout();
    res.json({ ok: true });
  } catch (err) {
    res.status(503).json({ error: err.message });
  }
});

app.post("/send", async (req, res) => {
  const { to, message } = req.body || {};
  if (typeof to !== "string" || typeof message !== "string" || !to.trim() || !message.trim()) return res.status(400).json({ error: "'to' and 'message' are required" });
  try {
    const id = await session.sendMessage(to, message);
    res.json({ id, status: "accepted" });
  } catch (err) {
    res.status(503).json({ error: err.message });
  }
});

app.get("/status/:id", (req, res) => {
  res.json({ id: req.params.id, status: session.getStatus(req.params.id) });
});

app.get("/check/:number", async (req, res) => {
  try {
    const result = await session.checkNumber(req.params.number);
    res.json(result);
  } catch (err) {
    res.status(503).json({ error: err.message });
  }
});

app.get("/profile/:number", async (req, res) => {
  try {
    const number = String(req.params.number || "");
    if (!/^\+?[0-9(). -]{7,24}$/.test(number)) return res.status(400).json({ error: "Invalid phone number" });
    const result = await session.inspectNumber(number);
    res.json(result);
  } catch (err) {
    res.status(503).json({ error: err.message });
  }
});

app.get("/provider-identity", (_req, res) => {
  const id = session.isReady() ? session.sock?.user?.id : null;
  if (!id) return res.status(409).json({ error: "WhatsApp account is not linked" });
  res.json({ account: String(id).replace(/:\d+@/, "@") });
});

app.get("/messages", (req, res) => {
  const since = Number(req.query.since || 0);
  res.json({ messages: session.drainInboxSince(since) });
});


let providerStarted = false;
function startProvider() {
  if (providerStarted) return;
  providerStarted = true;
  session.start().catch(err => {
    console.error("Failed to start WhatsApp session:", err);
    session.scheduleReconnect();
  });
}

app.listen(PORT, "127.0.0.1", () => {
  console.log(`wa-engine bridge listening on http://127.0.0.1:${PORT}`);
  console.log(`Token file: ${TOKEN_FILE}`);
  if (RELAY_URL === "off") startProvider();
  if (RELAY_URL !== "off") {
    relay = startRelay({ url: RELAY_URL, token, port: PORT, currentSession: currentCrmSession,
      onRevoked: () => { crmSession = null; pairingError = "CRM session ended. Connect again."; } });
    void beginPairing();
  }
});
