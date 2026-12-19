using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Text;
using System.Text.Json;
using PhoneEngine.Services;
using Xunit;

namespace PhoneEngine.Tests;

/// <summary>
/// End-to-end tests for the localhost bridge: a real <see cref="BridgeServer"/>
/// on a real socket, driven with a real HTTP client. Handlers are supplied by the
/// test in place of <c>EngineHost</c>, because the engine's own handlers need
/// Windows Bluetooth. Everything below the handler boundary is the shipping code.
/// </summary>
public sealed class BridgeHarness : IDisposable
{
    private static int _nextPort = 18800;

    public BridgeServer Server { get; }
    public HttpClient Client { get; } = new() { Timeout = TimeSpan.FromSeconds(10) };
    public string Token { get; }
    public List<string> Calls { get; } = new();

    private readonly string _folder;

    public BridgeHarness()
    {
        _folder = Path.Combine(Path.GetTempPath(), "phone-engine-bridge-tests", Guid.NewGuid().ToString("N"));
        var port = Interlocked.Increment(ref _nextPort);
        Server = new BridgeServer(new DiagnosticLogger(), $"http://127.0.0.1:{port}/", _folder);
        Token = File.ReadAllText(Server.TokenFilePath).Trim();
        Client.BaseAddress = new Uri(Server.Url);
        WireDefaultHandlers();
        Server.Start();
    }

    private void WireDefaultHandlers()
    {
        Server.HealthAsync = () => Record("health", new { ok = true, service = "Phone Engine Bridge", authRequired = true });
        Server.DevicesAsync = () => Record("devices", new { ok = true, devices = new[] { new { id = "dev-1", name = "Test Phone" } } });
        Server.RefreshDevicesAsync = () => Record("refresh-devices", new { ok = true, devices = Array.Empty<object>() });
        Server.MessagesAsync = (limit, device) => Record($"messages:{limit}:{device ?? "<null>"}", new { ok = true, count = 0 });
        Server.RefreshInboxAsync = (limit, device) => Record($"refresh-inbox:{limit}:{device ?? "<null>"}", new { ok = true });
        Server.ContactsAsync = () => Record("contacts", new { ok = true, contacts = Array.Empty<object>() });
        Server.RefreshContactsAsync = device => Record($"refresh-contacts:{device ?? "<null>"}", new { ok = true });
        Server.CallsAsync = device => Record($"calls:{device ?? "<null>"}", new { ok = true, calls = Array.Empty<object>() });
        Server.RefreshCallsAsync = device => Record($"refresh-calls:{device ?? "<null>"}", new { ok = true });
        Server.SendSmsAsync = (phone, message, device) => Record($"send-sms:{phone}:{message}:{device}", new { ok = true });
        Server.CallAsync = (phone, device) => Record($"call:{phone}:{device}", new { ok = true });
        Server.AnswerAsync = (device, number, callId) => Record($"answer:{device ?? "<null>"}:{number ?? "<null>"}:{callId ?? "<null>"}", new { ok = true });
        Server.DeclineAsync = (device, number, callId) => Record($"decline:{device ?? "<null>"}:{number ?? "<null>"}:{callId ?? "<null>"}", new { ok = true });
        Server.HangupAsync = (device, attempt, number, callId) => Record($"hangup:{device ?? "<null>"}" + (attempt is null ? "" : $":{attempt}:{number}:{callId}"), new { ok = true });
        Server.HoldAsync = (device, number, callId) => Record($"hold:{device ?? "<null>"}" + (number is null && callId is null ? "" : $":{number}:{callId}"), new { ok = true });
        Server.DtmfAsync = (digit, device, number, callId) => Record($"dtmf:{digit}:{device}" + (number is null && callId is null ? "" : $":{number}:{callId}"), new { ok = true });
    }

    private Task<object> Record(string call, object result)
    {
        lock (Calls) Calls.Add(call);
        return Task.FromResult(result);
    }

    public HttpRequestMessage Authorized(HttpMethod method, string path, object? body = null)
    {
        var request = new HttpRequestMessage(method, path);
        request.Headers.Add("X-Phone-Engine-Token", Token);
        if (body is not null) request.Content = JsonContent.Create(body);
        return request;
    }

    public async Task<JsonElement> JsonAsync(HttpResponseMessage response)
        => JsonDocument.Parse(await response.Content.ReadAsStringAsync()).RootElement;

    public void Dispose()
    {
        Client.Dispose();
        Server.Dispose();
        try { Directory.Delete(_folder, recursive: true); } catch (IOException) { }
    }
}

public class BridgeTokenProtectionTests
{
    [Fact]
    public async Task HealthIsTheOnlyEndpointReachableWithoutTheToken()
    {
        using var harness = new BridgeHarness();

        var health = await harness.Client.GetAsync("health");
        Assert.Equal(HttpStatusCode.OK, health.StatusCode);
        Assert.True((await harness.JsonAsync(health)).GetProperty("ok").GetBoolean());

        var root = await harness.Client.GetAsync("");
        Assert.Equal(HttpStatusCode.OK, root.StatusCode);
    }

    [Theory]
    [InlineData("devices")]
    [InlineData("refresh-devices")]
    [InlineData("messages")]
    [InlineData("refresh-inbox")]
    [InlineData("contacts")]
    [InlineData("refresh-contacts")]
    [InlineData("calls")]
    [InlineData("refresh-calls")]
    [InlineData("send-sms")]
    [InlineData("call")]
    [InlineData("hangup")]
    public async Task EveryOtherEndpointRefusesAnUnauthenticatedRequest(string path)
    {
        using var harness = new BridgeHarness();

        var response = await harness.Client.GetAsync(path);

        Assert.Equal(HttpStatusCode.Unauthorized, response.StatusCode);
        var json = await harness.JsonAsync(response);
        Assert.False(json.GetProperty("ok").GetBoolean());
        Assert.Equal("Bridge authentication required.", json.GetProperty("error").GetString());
        Assert.Empty(harness.Calls);   // the handler was never reached
    }

    [Theory]
    [InlineData("")]
    [InlineData("   ")]
    [InlineData("wrong-token")]
    public async Task AnIncorrectTokenIsRejected(string token)
    {
        using var harness = new BridgeHarness();
        var request = new HttpRequestMessage(HttpMethod.Get, "devices");
        request.Headers.TryAddWithoutValidation("X-Phone-Engine-Token", token);

        Assert.Equal(HttpStatusCode.Unauthorized, (await harness.Client.SendAsync(request)).StatusCode);
        Assert.Empty(harness.Calls);
    }

    [Fact]
    public async Task ATokenOfTheWrongLengthIsRejectedWithoutComparingContent()
    {
        using var harness = new BridgeHarness();
        foreach (var candidate in new[] { harness.Token[..^1], harness.Token + "a" })
        {
            var request = new HttpRequestMessage(HttpMethod.Get, "devices");
            request.Headers.Add("X-Phone-Engine-Token", candidate);
            Assert.Equal(HttpStatusCode.Unauthorized, (await harness.Client.SendAsync(request)).StatusCode);
        }
    }

    [Fact]
    public async Task TheTokenIsAlsoAcceptedAsABearerCredential()
    {
        using var harness = new BridgeHarness();
        var request = new HttpRequestMessage(HttpMethod.Get, "devices");
        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", harness.Token);

        Assert.Equal(HttpStatusCode.OK, (await harness.Client.SendAsync(request)).StatusCode);
        Assert.Equal(new[] { "devices" }, harness.Calls);
    }

    [Fact]
    public async Task AWrongBearerCredentialIsRejected()
    {
        using var harness = new BridgeHarness();
        var request = new HttpRequestMessage(HttpMethod.Get, "devices");
        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", new string('z', harness.Token.Length));

        Assert.Equal(HttpStatusCode.Unauthorized, (await harness.Client.SendAsync(request)).StatusCode);
    }

    [Fact]
    public void TheTokenIsAtLeast64HexCharactersAndPersistsAcrossRestarts()
    {
        var folder = Path.Combine(Path.GetTempPath(), "phone-engine-token-tests", Guid.NewGuid().ToString("N"));
        try
        {
            using var first = new BridgeServer(new DiagnosticLogger(), "http://127.0.0.1:18999/", folder);
            var token = File.ReadAllText(first.TokenFilePath).Trim();

            Assert.Equal(64, token.Length);
            Assert.Matches("^[0-9a-f]{64}$", token);

            using var second = new BridgeServer(new DiagnosticLogger(), "http://127.0.0.1:18999/", folder);
            Assert.Equal(token, File.ReadAllText(second.TokenFilePath).Trim());
        }
        finally
        {
            try { Directory.Delete(folder, recursive: true); } catch (IOException) { }
        }
    }

    [Fact]
    public void AShortOrCorruptStoredTokenIsReplacedRatherThanTrusted()
    {
        var folder = Path.Combine(Path.GetTempPath(), "phone-engine-token-tests", Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(folder);
        File.WriteAllText(Path.Combine(folder, "bridge-token.txt"), "too-short");
        try
        {
            using var bridge = new BridgeServer(new DiagnosticLogger(), "http://127.0.0.1:18998/", folder);
            var token = File.ReadAllText(bridge.TokenFilePath).Trim();
            Assert.Equal(64, token.Length);
            Assert.NotEqual("too-short", token);
        }
        finally
        {
            try { Directory.Delete(folder, recursive: true); } catch (IOException) { }
        }
    }

    [Fact]
    public void TheBridgeUrlIsAlwaysLocalhostAndSlashTerminated()
    {
        var folder = Path.Combine(Path.GetTempPath(), "phone-engine-url-tests", Guid.NewGuid().ToString("N"));
        try
        {
            using var withoutSlash = new BridgeServer(new DiagnosticLogger(), "http://127.0.0.1:18997", folder);
            Assert.Equal("http://127.0.0.1:18997/", withoutSlash.Url);
            using var withSlash = new BridgeServer(new DiagnosticLogger(), "http://127.0.0.1:18997/", folder);
            Assert.Equal("http://127.0.0.1:18997/", withSlash.Url);
        }
        finally
        {
            try { Directory.Delete(folder, recursive: true); } catch (IOException) { }
        }
    }
}

public class BridgeRoutingTests
{
    [Fact]
    public async Task EachReadEndpointReachesItsOwnHandler()
    {
        using var harness = new BridgeHarness();

        foreach (var path in new[] { "devices", "contacts", "calls" })
        {
            var response = await harness.Client.SendAsync(harness.Authorized(HttpMethod.Get, path));
            Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        }

        Assert.Equal(new[] { "devices", "contacts", "calls:<null>" }, harness.Calls);
    }

    [Fact]
    public async Task CallHistoryReadForwardsTheNamedHandset()
    {
        using var harness = new BridgeHarness();
        var response = await harness.Client.SendAsync(harness.Authorized(HttpMethod.Get, "calls?device=device:handset-b"));
        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        Assert.Equal("calls:device:handset-b", harness.Calls[^1]);
    }

    [Fact]
    public async Task PathMatchingIgnoresCaseAndSurroundingSlashes()
    {
        using var harness = new BridgeHarness();

        foreach (var path in new[] { "DEVICES", "/devices/", "Devices" })
        {
            Assert.Equal(HttpStatusCode.OK, (await harness.Client.SendAsync(harness.Authorized(HttpMethod.Get, path))).StatusCode);
        }
        Assert.Equal(3, harness.Calls.Count);
    }

    [Fact]
    public async Task AnUnknownEndpointReportsTheSupportedList()
    {
        using var harness = new BridgeHarness();

        var response = await harness.Client.SendAsync(harness.Authorized(HttpMethod.Get, "not-a-real-endpoint"));
        var json = await harness.JsonAsync(response);

        Assert.False(json.GetProperty("ok").GetBoolean());
        Assert.Equal("Unknown endpoint.", json.GetProperty("error").GetString());
        var endpoints = json.GetProperty("endpoints").EnumerateArray().Select(item => item.GetString()).ToArray();
        Assert.Equal(new[] {
            "/health", "/devices", "/refresh-devices", "/messages", "/refresh-inbox", "/diagnostics",
            "/contacts", "/refresh-contacts", "/calls", "/refresh-calls", "/handset-call-state", "/send-sms", "/call",
            "/answer", "/decline", "/hangup", "/hold", "/dtmf"
        }.OrderBy(path => path), endpoints.OrderBy(path => path));
        Assert.Contains("/send-sms", endpoints);
        Assert.Contains("/hold", endpoints);
        Assert.Empty(harness.Calls);
    }

    [Fact]
    public async Task TheMessageLimitIsParsedAndClampedToTheSupportedRange()
    {
        using var harness = new BridgeHarness();

        foreach (var (query, expected) in new[] { ("?limit=17", 17), ("?limit=0", 1), ("?limit=9999", 500), ("?limit=abc", 250), ("", 250) })
        {
            await harness.Client.SendAsync(harness.Authorized(HttpMethod.Get, "messages" + query));
            Assert.Equal($"messages:{expected}:<null>", harness.Calls[^1]);
        }
    }

    [Fact]
    public async Task CachedMessagesForwardTheExactDeviceSelector()
    {
        using var harness = new BridgeHarness();
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Get, "messages?limit=2&device=device:abc"));
        Assert.Equal("messages:2:device:abc", harness.Calls[^1]);
    }

    [Fact]
    public async Task RefreshInboxForwardsBothTheLimitAndTheDeviceSelector()
    {
        using var harness = new BridgeHarness();

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "refresh-inbox?limit=50&device=device:abc"));
        Assert.Equal("refresh-inbox:50:device:abc", harness.Calls[^1]);

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "refresh-inbox"));
        Assert.Equal("refresh-inbox:250:<null>", harness.Calls[^1]);
    }

    [Theory]
    [InlineData("refresh-contacts", "round-robin")]
    [InlineData("refresh-calls", "selected")]
    public async Task PbapRefreshForwardsTheDeviceSelector(string path, string device)
    {
        using var harness = new BridgeHarness();
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, $"{path}?device={device}"));
        Assert.Equal($"{path}:{device}", harness.Calls[^1]);
    }

    [Fact]
    public async Task AnUnconfiguredHandlerReportsItselfInsteadOfCrashing()
    {
        using var harness = new BridgeHarness();
        harness.Server.DevicesAsync = null;

        var json = await harness.JsonAsync(await harness.Client.SendAsync(harness.Authorized(HttpMethod.Get, "devices")));

        Assert.False(json.GetProperty("ok").GetBoolean());
        Assert.Equal("Devices handler not configured.", json.GetProperty("error").GetString());
    }

    [Fact]
    public async Task AHandlerThatThrowsBecomesA500WithoutLeakingTheException()
    {
        using var harness = new BridgeHarness();
        harness.Server.DevicesAsync = () => throw new InvalidOperationException("secret adapter path C:\\private");

        var response = await harness.Client.SendAsync(harness.Authorized(HttpMethod.Get, "devices"));
        var body = await response.Content.ReadAsStringAsync();

        Assert.Equal(HttpStatusCode.InternalServerError, response.StatusCode);
        Assert.Contains("Bridge request failed", body);
        Assert.DoesNotContain("C:\\private", body);
    }

    [Fact]
    public async Task ResponsesAreJsonAndNeverCached()
    {
        using var harness = new BridgeHarness();
        var response = await harness.Client.GetAsync("health");

        Assert.Equal("application/json", response.Content.Headers.ContentType?.MediaType);
        Assert.Equal("utf-8", response.Content.Headers.ContentType?.CharSet);
        Assert.Equal("no-store", string.Join(",", response.Headers.GetValues("Cache-Control")));
    }
}

public class BridgeMutationTests
{
    [Theory]
    [InlineData("send-sms")]
    [InlineData("call")]
    [InlineData("hangup")]
    [InlineData("hold")]
    [InlineData("dtmf")]
    public async Task MutationEndpointsRefuseAnythingButPost(string path)
    {
        using var harness = new BridgeHarness();

        foreach (var method in new[] { HttpMethod.Get, HttpMethod.Put, HttpMethod.Delete })
        {
            var response = await harness.Client.SendAsync(harness.Authorized(method, path));
            Assert.Equal(HttpStatusCode.MethodNotAllowed, response.StatusCode);
            Assert.Equal("Use POST.", (await harness.JsonAsync(response)).GetProperty("error").GetString());
        }
        Assert.Empty(harness.Calls);
    }

    [Fact]
    public async Task SendSmsForwardsPhoneMessageAndDeviceMode()
    {
        using var harness = new BridgeHarness();

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "send-sms",
            new { phone = "+12125550100", message = "hello", deviceMode = "device:dev-1" }));

        Assert.Equal("send-sms:+12125550100:hello:device:dev-1", harness.Calls[^1]);
    }

    [Fact]
    public async Task SendSmsAcceptsTheAlternateFieldNamesAndDefaultsTheDevice()
    {
        using var harness = new BridgeHarness();

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "send-sms",
            new { to = "+12125550100", body = "alt names" }));

        Assert.Equal("send-sms:+12125550100:alt names:selected", harness.Calls[^1]);
    }

    [Fact]
    public async Task AnEmptySendSmsBodyStillReachesTheHandlerWithEmptyArguments()
    {
        using var harness = new BridgeHarness();

        var request = harness.Authorized(HttpMethod.Post, "send-sms");
        request.Content = new StringContent("", Encoding.UTF8, "application/json");
        await harness.Client.SendAsync(request);

        // The handler is responsible for rejecting empty input, not the transport.
        Assert.Equal("send-sms:::selected", harness.Calls[^1]);
    }

    [Fact]
    public async Task NonStringJsonValuesAreCoercedRatherThanRejected()
    {
        using var harness = new BridgeHarness();

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "call", new { phone = 2125550100L, deviceMode = true }));

        Assert.Equal("call:2125550100:true", harness.Calls[^1]);
    }

    [Fact]
    public async Task CallForwardsPhoneAndDeviceModeIncludingTheAlternateNames()
    {
        using var harness = new BridgeHarness();

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "call", new { phone = "+12125550100", deviceMode = "round-robin" }));
        Assert.Equal("call:+12125550100:round-robin", harness.Calls[^1]);

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "call", new { number = "+12125550111", device = "device:dev-2" }));
        Assert.Equal("call:+12125550111:device:dev-2", harness.Calls[^1]);
    }

    [Theory]
    [InlineData("device:dev-7")]
    [InlineData("all")]
    [InlineData("")]
    public async Task LiteralDeviceIdentityIsNotTreatedAsARoutingMode(string id)
    {
        using var harness = new BridgeHarness();
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hangup", new { deviceId = id }));
        Assert.Equal("hangup:" + id, harness.Calls[^1]);
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hold", new { deviceId = id }));
        Assert.Equal("hold:" + id, harness.Calls[^1]);
    }

    [Fact]
    public async Task LegacyControlDeviceSelectorDecodesOnlyOnePrefix()
    {
        using var harness = new BridgeHarness();
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hangup", new { device = "device:device:dev-7" }));
        Assert.Equal("hangup:device:dev-7", harness.Calls[^1]);
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hold", new { device = "device:" }));
        Assert.Equal("hold:", harness.Calls[^1]);
    }

    [Fact]
    public async Task HangupForwardsTheNamedDeviceSoAnotherPhonesCallIsNotEnded()
    {
        using var harness = new BridgeHarness();

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hangup", new { deviceId = "dev-7" }));
        Assert.Equal("hangup:dev-7", harness.Calls[^1]);

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hangup", new { device = "dev-8" }));
        Assert.Equal("hangup:dev-8", harness.Calls[^1]);
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hangup", new {
            deviceId = "dev-8", dialAttemptId = "attempt-1", expectedNumber = "+12125550100", observedCallId = "2"
        }));
        Assert.Equal("hangup:dev-8:attempt-1:+12125550100:2", harness.Calls[^1]);
    }

    [Fact]
    public async Task AnswerAndDeclineForwardTheNamedCallerAndNativeCall()
    {
        using var harness = new BridgeHarness();
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "answer", new { deviceId = "dev-7" }));
        Assert.Equal("answer:dev-7:<null>:<null>", harness.Calls[^1]);
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "answer", new {
            deviceId = "dev-8", expectedNumber = "+12125550100", observedCallId = "4"
        }));
        Assert.Equal("answer:dev-8:+12125550100:4", harness.Calls[^1]);
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "decline", new {
            deviceId = "dev-8", phone = "+12125550100", callId = "4"
        }));
        Assert.Equal("decline:dev-8:+12125550100:4", harness.Calls[^1]);
    }

    [Fact]
    public async Task HangupWithNoBodyLeavesTheDeviceUnspecified()
    {
        using var harness = new BridgeHarness();
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hangup"));
        Assert.Equal("hangup:<null>", harness.Calls[^1]);
    }

    [Fact]
    public async Task HoldForwardsTheNamedDeviceSameAsHangup()
    {
        using var harness = new BridgeHarness();

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hold", new { deviceId = "dev-7" }));
        Assert.Equal("hold:dev-7", harness.Calls[^1]);

        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hold", new { device = "dev-8" }));
        Assert.Equal("hold:dev-8", harness.Calls[^1]);
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hold", new {
            deviceId = "dev-8", expectedNumber = "+12125550100", observedCallId = "4"
        }));
        Assert.Equal("hold:dev-8:+12125550100:4", harness.Calls[^1]);
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "dtmf", new {
            deviceId = "dev-8", digit = "5", phone = "+12125550100", callId = "4"
        }));
        Assert.Equal("dtmf:5:dev-8:+12125550100:4", harness.Calls[^1]);
    }

    [Fact]
    public async Task HoldWithNoBodyLeavesTheDeviceUnspecified()
    {
        using var harness = new BridgeHarness();
        await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "hold"));
        Assert.Equal("hold:<null>", harness.Calls[^1]);
    }

    [Fact]
    public async Task MalformedJsonSurfacesAsAServerErrorNotASilentSuccess()
    {
        using var harness = new BridgeHarness();

        var request = harness.Authorized(HttpMethod.Post, "send-sms");
        request.Content = new StringContent("{not json", Encoding.UTF8, "application/json");
        var response = await harness.Client.SendAsync(request);

        Assert.Equal(HttpStatusCode.InternalServerError, response.StatusCode);
        Assert.Empty(harness.Calls);
    }
}

public class BridgeLifecycleTests
{
    [Fact]
    public async Task TheBridgeServesManyConcurrentRequestsWithoutLosingAny()
    {
        using var harness = new BridgeHarness();

        var responses = await Task.WhenAll(Enumerable.Range(0, 60).Select(async index =>
        {
            var path = (index % 3) switch { 0 => "devices", 1 => "contacts", _ => "calls" };
            return await harness.Client.SendAsync(harness.Authorized(HttpMethod.Get, path));
        }));

        Assert.All(responses, response => Assert.Equal(HttpStatusCode.OK, response.StatusCode));
        Assert.Equal(60, harness.Calls.Count);
        Assert.Equal(20, harness.Calls.Count(call => call == "devices"));
    }

    [Fact]
    public void StartIsIdempotentSoASecondCallDoesNotRebindThePort()
    {
        using var harness = new BridgeHarness();
        harness.Server.Start();     // already started by the harness
        harness.Server.Start();
        Assert.EndsWith("/", harness.Server.Url);
    }

    [Fact]
    public async Task DisposeStopsServingAndIsSafeToRepeat()
    {
        var harness = new BridgeHarness();
        var url = harness.Server.Url;
        Assert.Equal(HttpStatusCode.OK, (await harness.Client.GetAsync("health")).StatusCode);

        harness.Server.Dispose();
        harness.Server.Dispose();   // second dispose must not throw

        using var client = new HttpClient { Timeout = TimeSpan.FromSeconds(5) };
        await Assert.ThrowsAnyAsync<Exception>(() => client.GetAsync(url + "health"));
        harness.Dispose();
    }

    [Fact]
    public void AnEngineCanBeRestartedOnTheSamePortAfterShutdown()
    {
        var folder = Path.Combine(Path.GetTempPath(), "phone-engine-restart-tests", Guid.NewGuid().ToString("N"));
        try
        {
            const string url = "http://127.0.0.1:18996/";
            var first = new BridgeServer(new DiagnosticLogger(), url, folder);
            first.HealthAsync = () => Task.FromResult<object>(new { ok = true });
            first.Start();
            first.Dispose();

            using var second = new BridgeServer(new DiagnosticLogger(), url, folder);
            second.HealthAsync = () => Task.FromResult<object>(new { ok = true });
            second.Start();     // the port must have been released
            Assert.Equal(url, second.Url);
        }
        finally
        {
            try { Directory.Delete(folder, recursive: true); } catch (IOException) { }
        }
    }
}


public class HfpDtmfTests
{
    [Fact]
    public async Task DtmfRoutesThroughAuthenticatedPostWithDevice()
    {
        using var harness = new BridgeHarness();
        var response = await harness.Client.SendAsync(harness.Authorized(HttpMethod.Post, "dtmf", new { deviceId = "dev-1", digit = "#" }));
        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        Assert.Equal("dtmf:#:dev-1", harness.Calls.Single());
    }

    [Theory]
    [InlineData("0")]
    [InlineData("#")]
    [InlineData("*")]
    public void DtmfCommandUsesOneValidatedDigit(string digit)
        => Assert.Equal("AT+VTS=" + digit, HfpDialerClient.BuildDtmfCommand(digit));

    [Theory]
    [InlineData("")]
    [InlineData("12")]
    [InlineData("A")]
    [InlineData("1\rAT")]
    public void DtmfRejectsInvalidDigits(string digit)
        => Assert.Throws<ArgumentException>(() => HfpDialerClient.BuildDtmfCommand(digit));

    [Theory]
    [InlineData("OK", true)]
    [InlineData("\r\nOK\r\n", true)]
    [InlineData("<no response>", false)]
    [InlineData("ERROR", false)]
    [InlineData("NOT OK", false)]
    [InlineData("OK\r\nNO CARRIER", false)]
    public void HfpSuccessRequiresPositiveAcknowledgment(string response, bool expected)
        => Assert.Equal(expected, EngineHost.IsHfpCommandConfirmed(response));
}
