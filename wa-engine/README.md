# Aurora WhatsApp engine — UNTESTED source

This engine keeps WhatsApp provider session data in its own local data directory. Run separate engine directories and ports for separate WhatsApp numbers. The local HTTP bridge uses an automatically generated token in `bridge-token.txt`; it is never entered into the CRM UI.

To connect a remote CRM relay, set `WA_ENGINE_RELAY_URL` to the authorized `/api/v1/wa/relay` WebSocket URL. The engine requests CRM browser approval automatically on startup. Open `http://127.0.0.1:<WA_ENGINE_PORT>/link`, compare the code, and approve the connection in your already signed-in CRM browser. The CRM credential stays in memory and is scoped to this relay; browser sign-out revokes it. Each provider directory remains bound to its own account and organization. A different account, or a legacy directory with unbound credentials, requires a fresh directory and normal QR linking. The locally generated HTTP bridge token is unchanged. Use Connect again after session expiry.

`WA_ENGINE_RELAY_URL=off` keeps the engine local. The local HTTP `/qr`, `/send`, `/messages`, `/status/:id`, `/check/:number`, `/profile/:number` and `/logout` routes still require the locally generated `X-WA-Engine-Token`, while `/health` is public on loopback. Provider session data remains under the engine's `auth` directory. Do not copy or merge one user's provider directory into another user's engine.

This source has not been tested with a real linked phone, native desktop handoff, PostgreSQL upgrade or a provider send. Historical test claims predate the current edits.
