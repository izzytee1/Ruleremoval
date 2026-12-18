using System.Net.WebSockets;
using System.Text;
using System.Text.Json;

namespace PhoneEngine.Services;

/// <summary>
/// Reaches a cloud-hosted backend that cannot dial back into this machine
/// (no public IP, sits behind NAT/CGNAT like any home or office network) by
/// dialing out to it instead -- the same direction any browser already
/// connects in. The backend sends bridge commands down this connection and
/// they are answered through the exact same <see cref="BridgeCommandRouter"/>
/// the local HTTP bridge uses, so a relay-connected engine behaves
/// identically to one polled on localhost. No inbound port is ever opened.
/// </summary>
public sealed class RelayClient : IDisposable
{
    private static readonly TimeSpan InitialRetryDelay = TimeSpan.FromSeconds(2);
    private static readonly TimeSpan MaxRetryDelay = TimeSpan.FromSeconds(60);

    private readonly DiagnosticLogger _log;
    private readonly BridgeCommandRouter _router;
    private readonly string _relayUrl;
    private readonly CrmRelaySession _session;
    private readonly JsonSerializerOptions _jsonOptions = new(JsonSerializerDefaults.Web);
    private readonly CancellationTokenSource _cts = new();
    private readonly SemaphoreSlim _sendGate = new(1, 1);
    private Task? _loopTask;
    private bool _disposed;

    public RelayClient(DiagnosticLogger log, BridgeCommandRouter router, string relayUrl, CrmRelaySession session)
    {
        _log = log;
        _router = router;
        _relayUrl = relayUrl;
        _session = session;
    }

    public void Start()
    {
        if (_loopTask is not null) return;
        _loopTask = Task.Run(() => RunForeverAsync(_cts.Token));
    }

    private async Task RunForeverAsync(CancellationToken ct)
    {
        var delay = InitialRetryDelay;
        while (!ct.IsCancellationRequested)
        {
            if (_session.ExpiresAt is { } expiresAt && expiresAt <= DateTimeOffset.UtcNow)
            {
                _log.Info("RELAY", "CRM session expired; restart PhoneEngine and sign in again.");
                break;
            }
            try
            {
                if (!await ConnectAndServeAsync(ct))
                {
                    _log.Info("RELAY", "CRM session rejected; restart PhoneEngine and sign in again.");
                    break;
                }
                delay = InitialRetryDelay; // a clean disconnect resets the backoff
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                break;
            }
            catch (Exception ex)
            {
                _log.Warn("RELAY", $"Relay connection lost: {ex.Message}");
            }
            if (ct.IsCancellationRequested) break;
            try { await Task.Delay(delay, ct); }
            catch (OperationCanceledException) { break; }
            delay = TimeSpan.FromSeconds(Math.Min(delay.TotalSeconds * 2, MaxRetryDelay.TotalSeconds));
        }
    }

    private async Task<bool> ConnectAndServeAsync(CancellationToken ct)
    {
        using var socket = new ClientWebSocket();
        socket.Options.SetRequestHeader("Authorization", "Bearer " + _session.Token);
        socket.Options.SetRequestHeader("X-Organization-ID", _session.OrganizationId);
        await socket.ConnectAsync(new Uri(_relayUrl), ct);
        _log.Info("RELAY", $"Connected to {_relayUrl}");

        var buffer = new byte[16 * 1024];
        while (socket.State == WebSocketState.Open && !ct.IsCancellationRequested)
        {
            using var stream = new MemoryStream();
            WebSocketReceiveResult result;
            do
            {
                result = await socket.ReceiveAsync(buffer, ct);
                if (result.MessageType == WebSocketMessageType.Close)
                    return (int?)result.CloseStatus is not (4401 or 4403);
                stream.Write(buffer, 0, result.Count);
            } while (!result.EndOfMessage);

            var raw = stream.ToArray();
            // Fire-and-forget: a slow command (an active HFP call) must not
            // block the read loop from answering an unrelated device poll
            // that arrives while it is in flight. EngineHost's own gates
            // (_hfpGate, _mapGate, _pbapGate) already serialize conflicting
            // hardware operations, the same way concurrent HTTP requests do.
            _ = HandleCommandAsync(socket, raw, ct);
        }
        return true;
    }

    private async Task HandleCommandAsync(ClientWebSocket socket, byte[] raw, CancellationToken ct)
    {
        string? requestId = null;
        try
        {
            var envelope = JsonSerializer.Deserialize<RelayCommand>(raw, _jsonOptions)
                ?? throw new InvalidOperationException("Empty relay command");
            requestId = envelope.Id;
            var query = envelope.Query ?? new Dictionary<string, string?>();
            var body = envelope.Body ?? new Dictionary<string, JsonElement>();
            var outcome = await _router.RouteAsync(envelope.Path, envelope.Method, query, () => Task.FromResult(body));
            await SendAsync(socket, new RelayResponse(requestId, outcome.StatusCode, outcome.Body), ct);
        }
        catch (Exception ex)
        {
            _log.Error("RELAY", $"Command handling failed: {ex.Message}");
            if (requestId is not null)
            {
                try { await SendAsync(socket, new RelayResponse(requestId, 500, new { ok = false, error = "Bridge request failed. Check engine logs." }), ct); }
                catch { /* the connection is likely already gone; the reconnect loop recovers it */ }
            }
        }
    }

    private async Task SendAsync(ClientWebSocket socket, RelayResponse response, CancellationToken ct)
    {
        var json = JsonSerializer.SerializeToUtf8Bytes(response, _jsonOptions);
        await _sendGate.WaitAsync(ct);
        try { await socket.SendAsync(json, WebSocketMessageType.Text, endOfMessage: true, ct); }
        finally { _sendGate.Release(); }
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _cts.Cancel();
        _cts.Dispose();
        _sendGate.Dispose();
    }

    private sealed record RelayCommand(string Id, string Path, string Method, Dictionary<string, string?>? Query, Dictionary<string, JsonElement>? Body);
    private sealed record RelayResponse(string Id, int Status, object Body);
}
