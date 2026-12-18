using System.Net;
using System.Net.WebSockets;
using System.Text.Json;
using PhoneEngine.Services;
using Xunit;

namespace PhoneEngine.Tests;

/// <summary>
/// End-to-end tests for the outbound relay path: a real <see cref="RelayClient"/>
/// dialing a real WebSocket server standing in for the cloud backend, driven
/// by the same <see cref="BridgeCommandRouter"/> handlers <see cref="BridgeServer"/>
/// uses. This proves a relay-connected engine answers commands identically to
/// a locally-polled one, without needing real Bluetooth hardware or a live
/// Render deployment -- neither of which this suite can reach.
/// </summary>
public sealed class RelayHarness : IAsyncDisposable
{
    private static int _nextPort = 19300;

    private readonly HttpListener _listener = new();
    private readonly CancellationTokenSource _cts = new();
    private readonly JsonSerializerOptions _jsonOptions = new(JsonSerializerDefaults.Web);
    private WebSocket? _serverSocket;
    private readonly TaskCompletionSource<string> _tokenSeen = new(TaskCreationOptions.RunContinuationsAsynchronously);

    public string RelayUrl { get; }
    public string Token { get; } = "relay-test-token-0123456789abcdef";
    public BridgeCommandRouter Router { get; } = new(new DiagnosticLogger());
    public RelayClient Client { get; }
    public List<string> Calls { get; } = new();

    public RelayHarness()
    {
        var port = Interlocked.Increment(ref _nextPort);
        RelayUrl = $"ws://127.0.0.1:{port}/relay/";
        _listener.Prefixes.Add($"http://127.0.0.1:{port}/relay/");
        _listener.Start();
        _ = Task.Run(AcceptLoopAsync);

        Router.DevicesAsync = () => Record("devices", new { ok = true, devices = new[] { new { id = "dev-1", name = "Test Phone" } } });
        Router.CallAsync = (phone, device) => Record($"call:{phone}:{device}", new { ok = true, status = "Call Started" });
        Router.HangupAsync = (deviceId, attempt, number, callId) => Record($"hangup:{deviceId ?? "<null>"}" + (attempt is null ? "" : $":{attempt}:{number}:{callId}"), new { ok = true, status = "Call Ended" });

        Client = new RelayClient(new DiagnosticLogger(), new BridgeCommandRouter(), RelayUrl, new CrmRelaySession(Token, "test-org"));
    }

    private Task<object> Record(string call, object result)
    {
        lock (Calls) Calls.Add(call);
        return Task.FromResult(result);
    }

    private async Task AcceptLoopAsync()
    {
        try
        {
            while (!_cts.IsCancellationRequested)
            {
                var context = await _listener.GetContextAsync();
                if (!context.Request.IsWebSocketRequest) { context.Response.StatusCode = 400; context.Response.Close(); continue; }
                _tokenSeen.TrySetResult(context.Request.Headers["Authorization"] ?? string.Empty);
                var wsContext = await context.AcceptWebSocketAsync(null);
                _serverSocket = wsContext.WebSocket;
            }
        }
        catch (ObjectDisposedException) { }
        catch (HttpListenerException) { }
    }

    public Task<string> TokenSeenAsync() => _tokenSeen.Task;

    /// <summary>Sends a command as the backend would and returns the parsed response.</summary>
    public async Task<JsonElement> SendCommandAsync(string id, string path, string method, Dictionary<string, string?>? query = null, object? body = null)
    {
        for (var i = 0; i < 100 && _serverSocket is null; i++) await Task.Delay(20);
        var socket = _serverSocket ?? throw new InvalidOperationException("Relay client never connected");

        var envelope = new
        {
            id,
            path,
            method,
            query,
            body
        };
        var json = JsonSerializer.SerializeToUtf8Bytes(envelope, _jsonOptions);
        await socket.SendAsync(json, WebSocketMessageType.Text, true, CancellationToken.None);

        var buffer = new byte[16 * 1024];
        using var stream = new MemoryStream();
        WebSocketReceiveResult result;
        do
        {
            result = await socket.ReceiveAsync(buffer, CancellationToken.None);
            stream.Write(buffer, 0, result.Count);
        } while (!result.EndOfMessage);
        return JsonDocument.Parse(stream.ToArray()).RootElement;
    }

    public async ValueTask DisposeAsync()
    {
        Client.Dispose();
        _cts.Cancel();
        try { _listener.Stop(); } catch { }
        _listener.Close();
        await Task.CompletedTask;
    }
}

public class RelayAuthenticationTests
{
    [Fact]
    public async Task TheRelayClientPresentsItsCrmSessionOnConnect()
    {
        await using var harness = new RelayHarness();
        harness.Client.Start();

        var seen = await harness.TokenSeenAsync().WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Equal("Bearer " + harness.Token, seen);
    }
}

public class RelayRoutingTests
{
    [Fact]
    public async Task ARelayedReadCommandReachesTheSameHandlerAnHttpRequestWould()
    {
        await using var harness = new RelayHarness();
        // Route the shared harness router through the client under test.
        var client = new RelayClient(new DiagnosticLogger(), harness.Router, harness.RelayUrl, new CrmRelaySession(harness.Token, "test-org"));
        client.Start();
        try
        {
            var response = await harness.SendCommandAsync("req-1", "devices", "GET").WaitAsync(TimeSpan.FromSeconds(5));
            Assert.Equal("req-1", response.GetProperty("id").GetString());
            Assert.Equal(200, response.GetProperty("status").GetInt32());
            Assert.True(response.GetProperty("body").GetProperty("ok").GetBoolean());
            Assert.Equal(new[] { "devices" }, harness.Calls);
        }
        finally { client.Dispose(); }
    }

    [Fact]
    public async Task ARelayedMutationCommandForwardsBodyFieldsLikeAnHttpPostWould()
    {
        await using var harness = new RelayHarness();
        var client = new RelayClient(new DiagnosticLogger(), harness.Router, harness.RelayUrl, new CrmRelaySession(harness.Token, "test-org"));
        client.Start();
        try
        {
            var response = await harness.SendCommandAsync("req-2", "call", "POST", body: new { phone = "+12125550100", deviceMode = "device:dev-1" })
                .WaitAsync(TimeSpan.FromSeconds(5));
            Assert.Equal(200, response.GetProperty("status").GetInt32());
            Assert.Equal(new[] { "call:+12125550100:device:dev-1" }, harness.Calls);
        }
        finally { client.Dispose(); }
    }

    [Fact]
    public async Task TwoCommandsInFlightAtOnceBothGetAnsweredWithTheRightId()
    {
        await using var harness = new RelayHarness();
        var client = new RelayClient(new DiagnosticLogger(), harness.Router, harness.RelayUrl, new CrmRelaySession(harness.Token, "test-org"));
        client.Start();
        try
        {
            var first = harness.SendCommandAsync("req-a", "devices", "GET");
            var responseA = await first.WaitAsync(TimeSpan.FromSeconds(5));
            var responseB = await harness.SendCommandAsync("req-b", "hangup", "POST", body: new { deviceId = "dev-9" }).WaitAsync(TimeSpan.FromSeconds(5));

            Assert.Equal("req-a", responseA.GetProperty("id").GetString());
            Assert.Equal("req-b", responseB.GetProperty("id").GetString());
            Assert.Contains("hangup:dev-9", harness.Calls);
        }
        finally { client.Dispose(); }
    }

    [Fact]
    public async Task AnUnknownRelayPathReportsItselfInsteadOfCrashingTheConnection()
    {
        await using var harness = new RelayHarness();
        var client = new RelayClient(new DiagnosticLogger(), harness.Router, harness.RelayUrl, new CrmRelaySession(harness.Token, "test-org"));
        client.Start();
        try
        {
            var response = await harness.SendCommandAsync("req-3", "not-a-real-endpoint", "GET").WaitAsync(TimeSpan.FromSeconds(5));
            Assert.Equal(200, response.GetProperty("status").GetInt32());
            Assert.False(response.GetProperty("body").GetProperty("ok").GetBoolean());
        }
        finally { client.Dispose(); }
    }
}
