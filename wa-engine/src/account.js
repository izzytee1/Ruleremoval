// Provider data is kept separate by account; CRM approval is memory-only.
import { existsSync, mkdirSync, readFileSync, writeFileSync, unlinkSync } from "fs";
import { homedir } from "os";
import path from "path";

export function apiBaseFromRelay(relayUrl) {
  const url = new URL(relayUrl);
  if (url.username || url.password || url.search || url.hash || !url.pathname.endsWith("/wa/relay") && !url.pathname.endsWith("/wa/relay/") ||
      (url.protocol !== "wss:" && !(url.protocol === "ws:" && ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname)))) {
    throw new Error("Use an explicit secure CRM relay or a loopback ws URL");
  }
  url.protocol = url.protocol === "ws:" ? "http:" : "https:";
  url.pathname = url.pathname.replace(/\/wa\/relay\/?$/, "");
  url.search = "";
  return url.toString().replace(/\/$/, "");
}

async function request(apiBase, endpoint, body) {
  const res = await fetch(`${apiBase}/auth/bridge/${endpoint}`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body), redirect: "error", signal: AbortSignal.timeout(15000),
  });
  if (!res.ok) throw new Error(`CRM connection request failed (${res.status})`);
  return res.json();
}

export class Account {
  constructor(dataDir, { loginDirectory } = {}) {
    this.file = path.join(dataDir, "account.json");
    this.providerCredentials = path.join(dataDir, "auth", "creds.json");
    const shared = loginDirectory || path.join(homedir(), ".wa-engine");
    const legacy = path.join(shared, "login.json");
    // The old saved username is unnecessary; remove any old plaintext password too.
    if (existsSync(legacy)) unlinkSync(legacy);
    mkdirSync(dataDir, { recursive: true });
  }

  current() {
    if (!existsSync(this.file)) return null;
    return JSON.parse(readFileSync(this.file, "utf8"));
  }

  begin(apiBase) { return request(apiBase, "start", { kind: "wa" }); }

  async poll(apiBase, pairing) {
    const session = await request(apiBase, "poll", { id: pairing.id, secret: pairing.secret });
    if (session.pending) return null;
    if (!session.token || !session.organizationId || !session.user?.id) throw new Error("Invalid CRM approval");
    const current = this.current();
    if (current && (current.userId !== session.user.id || current.organizationId !== session.organizationId)) {
      throw new Error("This provider session belongs to another CRM account. Use a separate engine data directory.");
    }
    if (!current && existsSync(this.providerCredentials)) throw new Error("Existing WhatsApp credentials have no CRM account binding. Use a fresh engine directory and link again.");
    if (!current) writeFileSync(this.file, JSON.stringify({ organizationId: session.organizationId,
      userId: session.user.id, name: session.user.name }, null, 2), { mode: 0o600, flag: "wx" });
    return session;
  }
}
