# Forge Phone Engine 028

Headless Windows phone service used by Forge CRM. It provides Bluetooth HFP
calling, MAP SMS send/receive and message history, PBAP contacts and call
history, multi-device routing, reconnect logic, and a token-protected localhost
bridge.

Default bridge: `http://127.0.0.1:8765/`

The CRM backend connects to this bridge. A frontend should not read the
phone-engine token directly.

## Build and run

    tools\build.cmd        # dotnet build, Release
    tools\test.cmd         # dotnet test: protocol, SQLite, and bridge suites
    tools\run.cmd          # run against local Bluetooth hardware
    tools\publish.cmd      # framework-dependent win-x64 publish
    tools\verify-source.ps1  # source audit: no UI, no visual assets, no scanner

Requires the .NET 8 SDK. The project targets `net8.0-windows10.0.19041.0` and
sets `EnableWindowsTargeting`, so it compiles on a non-Windows CI machine, but
the Bluetooth paths only *run* on Windows with an adapter.

`tests/PhoneEngine.Tests` holds 146 xUnit tests that run anywhere, because
everything they touch is platform-neutral:

- OBEX/MAP packet construction and decoding, byte for byte.
- bMessage construction (SMS send) and parsing (SMS receive).
- The SQLite message history, against a real database file.
- The localhost bridge end to end: a real `BridgeServer` on a real socket,
  driven by a real HTTP client, including token rejection and method guards.
- The outbound relay end to end: a real `RelayClient` dialing a real
  WebSocket server standing in for the cloud backend, answering through the
  same handlers the local bridge uses.

They do NOT touch Bluetooth. See the hardware list below for what they cannot
prove.

## Reaching a cloud-hosted backend (relay mode)

The CRM backend's `phone_engine_url` setting only ever accepts a
`127.0.0.1`/`localhost` address (an intentional guard against dialing an
arbitrary host) -- so when the backend runs somewhere this machine cannot be
reached, such as Render, it cannot dial into this engine's local bridge no
matter how it is configured. This engine can instead dial *out* to the
backend, the same direction a browser already connects in, and answer
commands over that connection. No inbound port is ever opened and no
localhost restriction is loosened.

    tools\run.cmd --relay-url wss://<your-backend-host>/api/v1/phone/relay

(or set the `PHONE_ENGINE_RELAY_URL` environment variable instead of passing
`--relay-url`.) The engine opens the CRM browser for approval of its current
connection. Compare the code displayed by the engine with the CRM page, select
an organization if needed, and approve using the existing signed-in account.
No password is entered in the engine and no CRM credential is saved to disk.
The scoped relay credential expires or is revoked with the browser session.
Restart the engine to request another approval after expiration. The existing
locally generated HTTP bridge token remains unchanged. Named CRM users route
only through their authenticated live relays; the local token is not a substitute
for CRM authentication.

The engine reconnects automatically (2s, backing off to 60s) if the
connection drops, and a fresh connection replaces a stale one rather than
queuing behind it. While Windows already reports the preferred phone as
connected, the engine keeps one HFP session on that exact phone, reconnects
with the same backoff after a broken socket, and does not move to a different
phone during a call or replay the failed command. Observed incoming rings and
newly stored inbox messages are pushed as `call.incoming` and `sms.synced`.
This does not open a Windows pairing prompt or place a call by itself.

## Bridge endpoints

All require the `X-Phone-Engine-Token` header except `/health`.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Engine, MAP, RFCOMM, and HFP state |
| GET | `/devices` | Cached paired-phone snapshot |
| POST | `/refresh-devices` | Re-enumerate paired phones |
| GET | `/messages` | Message history from SQLite |
| POST | `/refresh-inbox` | MAP pull of inbox and sent folders |
| GET | `/contacts` | Cached PBAP contacts |
| POST | `/refresh-contacts` | PBAP contact pull |
| GET | `/calls` | Cached call history |
| POST | `/refresh-calls` | PBAP call-history pull |
| POST | `/send-sms` | MAP SMS push |
| POST | `/call` | HFP dial |
| POST | `/hangup` | HFP hang up; accepts `deviceId` to name the phone |
| POST | `/hold` | HFP hold/resume; accepts `deviceId` |
| POST | `/dtmf` | HFP tone, requires `deviceId` and one `digit` (0-9, *, #) |

`deviceMode` accepts `selected`, `round-robin`, or `device:<id>`. An unavailable explicitly named device is rejected rather than using a different phone. Dial, hold and DTMF require a positive HFP acknowledgment; DTMF digits are redacted from HFP logs. The .NET build and real Bluetooth behavior require qualification.

## Windows Bluetooth hardware tests still required

Nothing below can be proven on a Linux or cloud machine. Each one needs a
Windows host with a Bluetooth adapter and at least one paired phone.

1. **Adapter and pairing** — engine starts, `/devices` lists the paired phone
   with `BluetoothConnectionStatus=Connected`.
2. **HFP dial** — `/call` places a real outbound call; the phone rings the
   destination. Confirm the `ATD` sequence works without `ATE0`.
3. **HFP hang up** — `/hangup` ends that call, and `/hangup` naming a different
   `deviceId` is refused rather than ending the wrong call.
4. **HFP failure responses** — dial a busy or invalid number and confirm
   `NO CARRIER`, `BUSY`, and `+CME ERROR` are reported as a failed call.
5. **MAP OBEX connect** — confirm which of the five connect profiles the phone
   accepts, and that a Connection ID is returned.
6. **MAP SMS send** — `/send-sms` delivers a real SMS, and the provisional
   `local-sent-*` row reconciles against the phone's Sent folder on the next
   `/refresh-inbox`.
7. **MAP inbox and sent pull** — `/refresh-inbox` returns real message bodies,
   including a message long enough to exercise the OBEX Continue path.
8. **MAP reconnect** — disconnect the phone mid-pull and confirm the retry and
   `ReconnectMapSessionForDeviceAsync` path recovers.
9. **PBAP contacts** — `/refresh-contacts` returns real contacts, including
   quoted-printable and Base64 encoded names.
10. **PBAP call history** — `/refresh-calls` returns incoming, outgoing, and
    missed calls from `ich`/`och`/`mch`, with names resolved from contacts.
11. **Multi-phone routing** — with two phones paired and connected, confirm
    `selected`, `round-robin`, and `device:<id>` each pick the intended phone and
    that per-device send counts increment correctly.
12. **Token protection** — confirm a request without `X-Phone-Engine-Token` is
    rejected with 401, and that the token file is created in
    `%LOCALAPPDATA%\PhoneEngine\bridge-token.txt`.
13. **SQLite persistence** — restart the engine and confirm message history
    reloads newest-first from `%LOCALAPPDATA%\PhoneEngine\Data`.
14. **Long-run stability** — leave the engine running with periodic refreshes and
    confirm memory stays flat now that the packet and diagnostic logs are
    bounded.
