// Outbound link to a cloud-hosted CRM backend (Render), which can't dial
// 127.0.0.1:8766 on this PC. same protocol as phone-engine's relay: the
// backend sends {id, path, method, query, body}; we run it against our own
// localhost bridge and answer {id, status, body}. Reconnects with backoff.

const ALLOWED_PATH = /^\/(health|qr|logout|send|messages|provider-identity|status\/[\w-]{1,128}|check\/\+?\d{7,15}|profile\/\+?\d{7,15})$/;
const PING_MS = 25000;

export function startRelay({ url, token, port, currentSession, onRevoked }) {
  let delay = 1000;
  let current = null;
  let retryTimer = null;

  async function forward({ path, method, query, body }) {
    if (typeof path !== "string" || !ALLOWED_PATH.test(path)) return { status: 404, body: { error: "Unknown bridge path" } };
    const verb = method === "POST" ? "POST" : "GET";
    const qs = new URLSearchParams(query && typeof query === "object" ? query : {}).toString();
    try {
      const res = await fetch(`http://127.0.0.1:${port}${path}${qs ? `?${qs}` : ""}`, {
        method: verb,
        headers: { "X-WA-Engine-Token": token, "Content-Type": "application/json" },
        body: verb === "POST" ? JSON.stringify(body || {}) : undefined,
      });
      return { status: res.status, body: await res.json().catch(() => ({})) };
    } catch (err) {
      return { status: 503, body: { error: err.message } };
    }
  }

  function connect() {
    clearTimeout(retryTimer);
    const session = currentSession();
    if (!session?.token || !session.organizationId) return retry();
    let ws;
    let ping;
    try {
      ws = new WebSocket(url, { headers: { Authorization: `Bearer ${session.token}`, "X-Organization-ID": session.organizationId } });
    } catch (err) {
      console.error("Relay connect failed:", err.message);
      return retry();
    }
    current = ws;
    ws.addEventListener("open", () => {
      delay = 1000;
      console.log(`Relay connected: ${url}`);
      ping = setInterval(() => { try { ws.send(JSON.stringify({ event: "ping" })); } catch {} }, PING_MS);
    });
    ws.addEventListener("message", async (event) => {
      let msg;
      try { msg = JSON.parse(String(event.data)); } catch { return; }
      if (!msg || typeof msg.id !== "string") return;
      const reply = await forward(msg);
      try { ws.send(JSON.stringify({ id: msg.id, ...reply })); } catch {}
    });
    ws.addEventListener("close", (event) => {
      clearInterval(ping);
      if (current === ws) {
        current = null;
        if (event.code === 4401) { onRevoked?.(); console.error(`CRM session expired or revoked; connect again at http://127.0.0.1:${port}/link`); }
        retry();
      }
    });
    ws.addEventListener("error", () => {}); // "close" always follows
  }

  function retry() {
    clearTimeout(retryTimer);
    retryTimer = setTimeout(connect, delay);
    delay = Math.min(delay * 2, 30000);
  }

  connect();
  return { reconnect() { delay = 500; clearTimeout(retryTimer); if (current) current.close(); else connect(); } };
}
