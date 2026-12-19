using System.Net.WebSockets;
using System.Text.Json;
using System.Threading.Channels;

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
    private static readonly TimeSpan ConnectTimeout = TimeSpan.FromSeconds(15);
    private static readonly TimeSpan SendTimeout = TimeSpan.FromSeconds(10);
    private static readonly JsonSerializerOptions JsonOptions = new(JsonSerializerDefaults.Web);
    internal const int EventQueueCapacity = 16;

    private readonly DiagnosticLogger _log;
    private readonly BridgeCommandRouter _router;
    private readonly string _relayUrl;
    private readonly CrmRelaySession _session;
    private readonly Channel<byte[]> _events = Channel.CreateBounded<byte[]>(new BoundedChannelOptions(EventQueueCapacity)
    {
        // TryWrite returns false when full instead of blocking the phone.
        FullMode = BoundedChannelFullMode.Wait,
        SingleReader = true,
        SingleWriter = false
    });
    private readonly CancellationTokenSource _cts = new();
    private long _connectionEpoch;
    private Task? _loopTask;
    private bool _disposed;

    public RelayClient(DiagnosticLogger log, BridgeCommandRouter router, string relayUrl, CrmRelaySession session)
    {
        _log = log;
        _router = router;
        _relayUrl = relayUrl;
        _session = session;
    }

    public long ConnectionEpoch => Interlocked.Read(ref _connectionEpoch);

    /// <summary>
    /// Queue one unsolicited phone event. There is no command id, so the CRM
    /// cannot mistake it for a reply, and a full or disconnected queue drops
    /// the frame instead of blocking the phone or replaying a command.
    /// </summary>
    public bool TryPublishEvent(string name, IReadOnlyDictionary<string, object?> data)
    {
        if (_disposed)
            return false;
        try
        {
            return _events.Writer.TryWrite(BuildEventFrame(name, data));
        }
        catch (ArgumentOutOfRangeException)
        {
            return false;
        }
    }

    internal static byte[] BuildEventFrame(string name, IReadOnlyDictionary<string, object?> data)
    {
        if (name is not ("call.incoming" or "call.state" or "sms.synced" or "phone.changed"))
            throw new ArgumentOutOfRangeException(nameof(name));
        return JsonSerializer.SerializeToUtf8Bytes(new Dictionary<string, object?>
        {
            ["event"] = name,
            ["data"] = data
        }, JsonOptions);
    }

    public void Start()
    {
        if (_loopTask is not null || _disposed) return;
        var token = _cts.Token;
        _loopTask = Task.Run(() => RunForeverAsync(token));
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
        using (var handshake = CancellationTokenSource.CreateLinkedTokenSource(ct))
        {
            handshake.CancelAfter(ConnectTimeout);
            await socket.ConnectAsync(new Uri(_relayUrl), handshake.Token);
        }
        _log.Info("RELAY", $"Connected to {_relayUrl}");
        Interlocked.Increment(ref _connectionEpoch);

        using var connection = CancellationTokenSource.CreateLinkedTokenSource(ct);
        var connectionToken = connection.Token;
        // Each socket has its own write gate. In-flight hardware commands may
        // outlive a disconnect; their replies must never block a new socket.
        // The managed gate stays alive with those commands (no WaitHandle).
        var sendGate = new SemaphoreSlim(1, 1);
        var pump = PumpEventsAsync(socket, sendGate, connectionToken);
        try
        {
            var buffer = new byte[16 * 1024];
            while (socket.State == WebSocketState.Open && !connectionToken.IsCancellationRequested)
            {
                using var stream = new MemoryStream();
                WebSocketReceiveResult result;
                do
                {
                    result = await socket.ReceiveAsync(buffer, connectionToken);
                    if (result.MessageType == WebSocketMessageType.Close)
                        return (int?)result.CloseStatus is not (4401 or 4403);
                    stream.Write(buffer, 0, result.Count);
                } while (!result.EndOfMessage);

                // Do not wait for hardware commands in the read loop. EngineHost
                // serializes conflicting operations; never replay a command
                // whose reply was lost during a disconnect.
                _ = HandleCommandAsync(socket, sendGate, stream.ToArray(), connectionToken);
            }
            return true;
        }
        finally
        {
            connection.Cancel();
            try { await pump.WaitAsync(TimeSpan.FromSeconds(1)); }
            catch { /* The pump stops with this socket. */ }
            while (_events.Reader.TryRead(out _)) { }
        }
    }

    private async Task PumpEventsAsync(WebSocket socket, SemaphoreSlim gate, CancellationToken ct)
    {
        try
        {
            while (await _events.Reader.WaitToReadAsync(ct))
            {
                while (_events.Reader.TryRead(out var frame))
                    await SendFrameAsync(socket, gate, frame, SendTimeout, ct);
            }
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
        }
        catch (Exception ex)
        {
            // A dropped notification is announced again from the next observation.
            // It is never turned into another AT or MAP command.
            _log.Warn("RELAY", $"Relay event was not delivered: {ex.Message}");
        }
    }

    private async Task HandleCommandAsync(ClientWebSocket socket, SemaphoreSlim sendGate, byte[] raw, CancellationToken ct)
    {
        string? requestId = null;
        RelayResponse response;
        try
        {
            ct.ThrowIfCancellationRequested();
            var envelope = JsonSerializer.Deserialize<RelayCommand>(raw, JsonOptions)
                ?? throw new InvalidOperationException("Empty relay command");
            requestId = envelope.Id;
            var query = envelope.Query ?? new Dictionary<string, string?>();
            var body = envelope.Body ?? new Dictionary<string, JsonElement>();
            ct.ThrowIfCancellationRequested();
            var outcome = await _router.RouteAsync(envelope.Path, envelope.Method, query, () => Task.FromResult(body));
            response = new RelayResponse(requestId, outcome.StatusCode, outcome.Body);
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            return;
        }
        catch (Exception ex)
        {
            _log.Error("RELAY", $"Command handling failed: {ex.Message}");
            if (requestId is null) return;
            response = new RelayResponse(requestId, 500, new { ok = false, error = "Bridge request failed. Check engine logs." });
        }

        // Dispatch may already have affected a handset. A failed reply must
        // not be retried, converted into a second reply, or moved to a new socket.
        if (ct.IsCancellationRequested) return;
        try
        {
            var json = JsonSerializer.SerializeToUtf8Bytes(response, JsonOptions);
            await SendFrameAsync(socket, sendGate, json, SendTimeout, ct);
        }
        catch (Exception ex)
        {
            if (!ct.IsCancellationRequested)
                _log.Warn("RELAY", $"Relay reply lost; command outcome may be uncertain: {ex.Message}");
        }
    }

    internal static async Task SendFrameAsync(WebSocket socket, SemaphoreSlim gate, byte[] json, TimeSpan timeout, CancellationToken ct)
    {
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
        deadline.CancelAfter(timeout);
        var entered = false;
        try
        {
            await gate.WaitAsync(deadline.Token);
            entered = true;
            await socket.SendAsync(new ArraySegment<byte>(json), WebSocketMessageType.Text, true, deadline.Token);
        }
        catch
        {
            // A partially written frame is not recoverable on this connection.
            // Abort only this socket so the receive loop reconnects.
            socket.Abort();
            throw;
        }
        finally
        {
            if (entered) gate.Release();
        }
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _cts.Cancel();
        _cts.Dispose();
    }

    private sealed record RelayCommand(string Id, string Path, string Method, Dictionary<string, string?>? Query, Dictionary<string, JsonElement>? Body);
    private sealed record RelayResponse(string Id, int Status, object Body);
}
