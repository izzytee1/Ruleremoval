import { mkdirSync, renameSync } from "fs";
import { EventEmitter } from "events";

const MAX_INBOX = 500;

// Wraps one Baileys connection: reconnect-on-drop, QR capture, delivery-tick
// tracking, and a bounded inbox the bridge polls from. Mirrors phone-engine's
// separation — this file only talks to WhatsApp, never to the CRM database.
export class WhatsAppSession extends EventEmitter {
  constructor(authDir) {
    super();
    this.authDir = authDir;
    mkdirSync(authDir, { recursive: true });
    this.sock = null;
    this.qr = null;
    this.connected = false;
    this.inbox = [];
    this.statusById = new Map(); // our send id -> {status, waId}
    this.contactNames = new Map();
    this.socketGeneration = 0;
    this.reconnectTimer = null;
  }

  async start() {
    const generation = ++this.socketGeneration;
    // Only provider startup requires the driver; pure inbox and routing logic
    // remains testable without a live account or provider installation.
    const [{ default: makeWASocket, useMultiFileAuthState, DisconnectReason }, { default: QRCode }] = await Promise.all([
      import("@whiskeysockets/baileys"), import("qrcode"),
    ]);
    const { state, saveCreds } = await useMultiFileAuthState(this.authDir);
    if (generation !== this.socketGeneration) return;
    const sock = makeWASocket({ auth: state, printQRInTerminal: false });
    this.sock = sock;

    sock.ev.on("creds.update", () => { if (generation === this.socketGeneration) return saveCreds(); });

    sock.ev.on("connection.update", async (update) => {
      if (generation !== this.socketGeneration) return;
      const { connection, lastDisconnect, qr } = update;
      if (qr) {
        const image = await QRCode.toDataURL(qr, { errorCorrectionLevel: "M", margin: 2, width: 360 });
        if (generation !== this.socketGeneration) return;
        this.qr = image;
        console.log("WhatsApp QR issued.");
        this.emit("qr", this.qr);
      }
      if (connection === "open") {
        this.connected = true;
        this.qr = null;
        this.emit("connected");
      }
      if (connection === "close") {
        this.connected = false;
        this.qr = null;
        const code = lastDisconnect?.error?.output?.statusCode;
        const loggedOut = code === DisconnectReason.loggedOut;
        console.log(`WhatsApp connection closed (code ${code ?? "none"})${loggedOut ? " — session logged out, moving it aside for a fresh QR" : ", reconnecting"}`);
        this.emit("disconnected", { code, willReconnect: true });
        // A logged-out session can never reconnect with the same creds. Keep
        // the dead creds (renamed, not deleted) and start clean so /qr serves
        // a new code instead of the bridge sitting at connected:false, hasQr:false.
        if (loggedOut) {
          this.clearAccountData();
          try { renameSync(this.authDir, `${this.authDir}-loggedout-${Date.now()}`); }
          catch (err) { console.error("Could not retire old WhatsApp credentials:", err.message); return; }
          mkdirSync(this.authDir, { recursive: true });
        }
        this.scheduleReconnect();
      }
    });

    sock.ev.on("messages.upsert", ({ messages, type }) => {
      if (generation !== this.socketGeneration) return;
      if (type !== "notify") return;
      for (const msg of messages || []) this.recordIncoming(msg);
    });

    sock.ev.on("contacts.upsert", (contacts) => {
      if (generation !== this.socketGeneration) return;
      for (const contact of contacts || []) {
        if (contact.id && (contact.name || contact.notify)) {
          this.contactNames.set(contact.id, String(contact.name || contact.notify).slice(0, 120));
        }
      }
    });
    sock.ev.on("contacts.update", (contacts) => {
      if (generation !== this.socketGeneration) return;
      for (const contact of contacts || []) {
        if (contact.id && (contact.name || contact.notify)) {
          this.contactNames.set(contact.id, String(contact.name || contact.notify).slice(0, 120));
        }
      }
    });

    sock.ev.on("messages.update", (updates) => {
      if (generation !== this.socketGeneration) return;
      for (const { key, update } of updates) {
        const receipt = update.status; // Baileys WAMessageStatus enum: 2=sent,3=delivered,4=read
        const entry = [...this.statusById.entries()].find(([, v]) => v.waMessageId === key.id);
        if (!entry) continue;
        const [id, value] = entry;
        const map = { 2: "sent", 3: "delivered", 4: "read" };
        const rank = { sent: 2, delivered: 3, read: 4 };
        if (map[receipt] && receipt > (rank[value.status] || 0)) this.statusById.set(id, { ...value, status: map[receipt] });
      }
    });
  }

  scheduleReconnect() {
    if (this.reconnectTimer) return;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.start().catch((err) => {
        console.error("WhatsApp reconnect failed:", err.message);
        this.scheduleReconnect();
      });
    }, 1000);
  }

  recordIncoming(msg) {
    if (!msg?.key?.id || !msg.key.remoteJid || msg.key.fromMe) return;
    const jid = msg.key.remoteJid;
    if (typeof jid !== "string" || !/@(?:s\.whatsapp\.net|lid)$/.test(jid)) return;
    if (msg.pushName) this.contactNames.set(jid, String(msg.pushName).slice(0, 120));
    if (this.inbox.some((item) => item.id === msg.key.id && item.waId === jid)) return;
    const timestamp = Number(msg.messageTimestamp) * 1000;
    if (!Number.isFinite(timestamp) || timestamp <= 0) return;
    const text = msg.message?.conversation || msg.message?.extendedTextMessage?.text || "";
    // Privacy-routed chats arrive on a "@lid" address; newer WhatsApp
    // builds attach the real number alongside it, so prefer that.
    const phoneJid = [msg.key.senderPn, msg.key.remoteJidAlt, jid].find(j => typeof j === "string" && /^\d{7,15}@s\.whatsapp\.net$/.test(j));
    this.inbox.push({ id: msg.key.id, waId: jid, from: phoneJid ? phoneJid.split("@")[0] : "", text, timestamp });
    if (this.inbox.length > MAX_INBOX) this.inbox.shift();
  }

  clearAccountData() {
    this.inbox = [];
    this.statusById.clear();
    this.contactNames.clear();
  }

  /** Forces a clean slate: drops the current WhatsApp session (if any) and
   * starts fresh so a new QR is always available on demand, instead of
   * waiting for Baileys to notice a stale/expired link on its own. Bumping
   * the generation first means the dying socket's own "close" handler
   * (which does this same rename-and-restart) sees a stale generation and
   * no-ops, so the two never race each other. */
  async logout() {
    this.socketGeneration++;
    if (this.reconnectTimer) { clearTimeout(this.reconnectTimer); this.reconnectTimer = null; }
    const sock = this.sock;
    this.sock = null;
    this.clearAccountData();
    this.connected = false;
    this.qr = null;
    if (sock) {
      try { await sock.logout(); } catch {}
      try { sock.end(new Error("manual logout")); } catch {}
    }
    renameSync(this.authDir, `${this.authDir}-loggedout-${Date.now()}`);
    mkdirSync(this.authDir, { recursive: true });
    await this.start();
  }

  isReady() {
    // Must be a real boolean: /health serializes this, and the socket object is circular JSON.
    return Boolean(this.connected && this.sock);
  }

  /** Real Baileys existence check (sock.onWhatsApp), not a guess — returns
   * whether `number` actually has a WhatsApp account, so a caller (the CRM
   * backend's auto-send cascade) can skip WhatsApp for numbers that aren't
   * really on it instead of firing a send that will just fail. */
  async checkNumber(number) {
    if (!this.isReady()) throw new Error("WhatsApp not connected");
    const digits = String(number).replace(/\D/g, "");
    const [result] = await this.sock.onWhatsApp(digits);
    return { exists: !!result?.exists, jid: result?.jid || null };
  }

  /** Check account availability and return only profile fields WhatsApp makes
   * available to this linked account. Names are included only when WhatsApp
   * has already supplied one through its synced contacts or a message. */
  async inspectNumber(number) {
    const checked = await this.checkNumber(number);
    if (!checked.exists || !checked.jid) return { ...checked, name: null, pictureUrl: null, about: null, business: null };
    const jid = checked.jid;
    const settled = async (operation) => {
      let timer;
      try {
        return await Promise.race([operation(), new Promise((_, reject) => {
          timer = setTimeout(() => reject(new Error("profile lookup timed out")), 5000);
        })]);
      } catch {
        return null;
      } finally {
        clearTimeout(timer);
      }
    };
    const [fullPictureUrl, statusRows, business] = await Promise.all([
      settled(() => this.sock.profilePictureUrl(jid, "image")),
      settled(() => this.sock.fetchStatus(jid)),
      typeof this.sock.getBusinessProfile === "function" ? settled(() => this.sock.getBusinessProfile(jid)) : Promise.resolve(null),
    ]);
    // Some accounts expose only WhatsApp's preview rendition to linked
    // devices. Try it after the full-image lookup before declaring that the
    // lead has no available avatar.
    const pictureUrl = fullPictureUrl || await settled(() => this.sock.profilePictureUrl(jid, "preview"));
    const about = Array.isArray(statusRows) ? (statusRows[0]?.status || null) : (statusRows?.status || null);
    return {
      ...checked,
      name: this.contactNames.get(jid) || null,
      pictureUrl: typeof pictureUrl === "string" ? pictureUrl : null,
      about: typeof about === "string" ? about.slice(0, 500) : null,
      business: business && typeof business === "object" ? {
        description: typeof business.description === "string" ? business.description.slice(0, 500) : null,
        category: typeof business.category === "string" ? business.category.slice(0, 120) : null,
      } : null,
    };
  }

  async sendMessage(to, text) {
    if (!this.isReady()) throw new Error("WhatsApp not connected");
    // The backend always calls this with a plain phone number, never a raw
    // JID — normalize_phone() there strips everything but digits before it
    // gets here. This validates that assumption defensively, so a future
    // caller can't send to an arbitrary WhatsApp JID/group by passing one
    // straight through.
    if (typeof to !== "string" || (to.includes("@") && !/^\d+@s\.whatsapp\.net$/.test(to))) {
      throw new Error("Refusing to send to a non-standard WhatsApp JID");
    }
    const digits = (to.includes("@") ? to.split("@")[0] : to).replace(/\D/g, "");
    if (!/^\d{7,15}$/.test(digits)) throw new Error("Invalid WhatsApp phone number");
    const jid = `${digits}@s.whatsapp.net`;
    const socket = this.sock;
    const result = await socket.sendMessage(jid, { text });
    const id = result?.key?.id;
    if (typeof id !== "string" || !id.trim()) throw new Error("WhatsApp send was not acknowledged");
    if (socket !== this.sock) throw new Error("WhatsApp account changed before send acknowledgment");
    this.statusById.set(id, { status: "accepted", waMessageId: id });
    return id;
  }

  getStatus(id) {
    return this.statusById.get(id)?.status || "unknown";
  }

  drainInboxSince(sinceTs) {
    return this.inbox.filter(m => m.timestamp > sinceTs);
  }
}
