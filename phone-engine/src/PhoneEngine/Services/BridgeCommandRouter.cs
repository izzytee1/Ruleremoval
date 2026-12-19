using System.Text.Json;

namespace PhoneEngine.Services;

/// <summary>
/// What every bridge endpoint means, independent of how the request arrived.
/// <see cref="BridgeServer"/> drives this from a local HTTP listener;
/// <see cref="RelayClient"/> drives the exact same instance from an outbound
/// WebSocket, so a cloud-hosted backend that cannot dial back into this
/// machine gets identical behavior to a caller on localhost.
/// </summary>
public sealed class BridgeCommandRouter
{
    private readonly DiagnosticLogger? _log;

    public Func<Task<object>>? HealthAsync { get; set; }
    public Func<Task<object>>? DevicesAsync { get; set; }
    public Func<Task<object>>? RefreshDevicesAsync { get; set; }
    public Func<int, string?, Task<object>>? MessagesAsync { get; set; }
    public Func<int, string?, Task<object>>? RefreshInboxAsync { get; set; }
    public Func<Task<object>>? ContactsAsync { get; set; }
    public Func<string?, Task<object>>? RefreshContactsAsync { get; set; }
    public Func<string?, Task<object>>? CallsAsync { get; set; }
    public Func<string?, Task<object>>? RefreshCallsAsync { get; set; }
    public Func<string, string, string?, Task<object>>? SendSmsAsync { get; set; }
    public Func<string, string?, Task<object>>? CallAsync { get; set; }
    public Func<string?, string?, string?, Task<object>>? AnswerAsync { get; set; }
    public Func<string?, string?, string?, Task<object>>? DeclineAsync { get; set; }
    public Func<string?, Task<object>>? HandsetCallStateAsync { get; set; }
    public Func<string?, string?, string?, string?, Task<object>>? HangupAsync { get; set; }
    public Func<string?, string?, string?, Task<object>>? HoldAsync { get; set; }
    public Func<string, string?, string?, string?, Task<object>>? DtmfAsync { get; set; }

    public BridgeCommandRouter(DiagnosticLogger? log = null)
    {
        _log = log;
    }

    public static string[] Endpoints() => new[]
    {
        "/health", "/devices", "/refresh-devices", "/messages", "/refresh-inbox", "/diagnostics",
        "/contacts", "/refresh-contacts", "/calls", "/refresh-calls", "/handset-call-state", "/send-sms", "/call", "/answer", "/decline", "/hangup", "/hold", "/dtmf"
    };

    /// <param name="readBodyAsync">
    /// Reads and parses the request body on demand -- only the mutation
    /// endpoints call it, so a GET never pays for it and a caller that has no
    /// body concept (e.g. a relay message that already carries parsed JSON)
    /// can hand back a completed value instead of doing real I/O.
    /// </param>
    public async Task<BridgeCommandResult> RouteAsync(
        string path,
        string method,
        IReadOnlyDictionary<string, string?> query,
        Func<Task<Dictionary<string, JsonElement>>> readBodyAsync)
    {
        var normalized = (path ?? string.Empty).Trim('/').ToLowerInvariant();
        try
        {
            return normalized switch
            {
                "" or "health" => Ok(HealthAsync is null ? new { ok = true, service = "Phone Engine Bridge" } : await HealthAsync()),
                "devices" => Ok(DevicesAsync is null ? Missing("Devices") : await DevicesAsync()),
                "refresh-devices" => Ok(RefreshDevicesAsync is null ? Missing("Refresh devices") : await RefreshDevicesAsync()),
                "messages" => Ok(MessagesAsync is null ? Missing("Messages") : await MessagesAsync(ParseInt(query.GetValueOrDefault("limit"), 250), query.GetValueOrDefault("device"))),
                "refresh-inbox" => Ok(RefreshInboxAsync is null ? Missing("Refresh inbox") : await RefreshInboxAsync(ParseInt(query.GetValueOrDefault("limit"), 250), query.GetValueOrDefault("device"))),
                "diagnostics" => Ok(new { ok = true, entries = (_log?.Entries ?? Array.Empty<PhoneEngine.Models.DiagnosticLogEntry>()).TakeLast(Math.Clamp(ParseInt(query.GetValueOrDefault("limit"), 200), 1, 500)) }),
                "contacts" => Ok(ContactsAsync is null ? Missing("Contacts") : await ContactsAsync()),
                "refresh-contacts" => Ok(RefreshContactsAsync is null ? Missing("Refresh contacts") : await RefreshContactsAsync(query.GetValueOrDefault("device"))),
                "calls" => Ok(CallsAsync is null ? Missing("Calls") : await CallsAsync(query.GetValueOrDefault("device"))),
                "refresh-calls" => Ok(RefreshCallsAsync is null ? Missing("Refresh calls") : await RefreshCallsAsync(query.GetValueOrDefault("device"))),
                "handset-call-state" => Ok(HandsetCallStateAsync is null ? Missing("Handset call state") : await HandsetCallStateAsync(query.GetValueOrDefault("deviceId"))),
                "send-sms" => await RouteMutationAsync(method, readBodyAsync, async payload => SendSmsAsync is null ? Missing("SMS") : await SendSmsAsync(
                    Get(payload, "phone") ?? Get(payload, "to") ?? string.Empty,
                    Get(payload, "message") ?? Get(payload, "body") ?? string.Empty,
                    Get(payload, "deviceMode") ?? Get(payload, "device") ?? "selected")),
                "call" => await RouteMutationAsync(method, readBodyAsync, async payload => CallAsync is null ? Missing("Call") : await CallAsync(
                    Get(payload, "phone") ?? Get(payload, "number") ?? string.Empty,
                    Get(payload, "deviceMode") ?? Get(payload, "device") ?? "selected")),
                "answer" => await RouteMutationAsync(method, readBodyAsync, async payload => AnswerAsync is null ? Missing("Answer") : await AnswerAsync(
                    GetControlDeviceId(payload), Get(payload, "expectedNumber") ?? Get(payload, "phone") ?? Get(payload, "number"),
                    Get(payload, "observedCallId") ?? Get(payload, "callId"))),
                "decline" => await RouteMutationAsync(method, readBodyAsync, async payload => DeclineAsync is null ? Missing("Decline") : await DeclineAsync(
                    GetControlDeviceId(payload), Get(payload, "expectedNumber") ?? Get(payload, "phone") ?? Get(payload, "number"),
                    Get(payload, "observedCallId") ?? Get(payload, "callId"))),
                "hangup" => await RouteMutationAsync(method, readBodyAsync, async payload => HangupAsync is null ? Missing("Hangup") : await HangupAsync(
                    GetControlDeviceId(payload), Get(payload, "dialAttemptId"),
                    Get(payload, "expectedNumber"), Get(payload, "observedCallId"))),
                "hold" => await RouteMutationAsync(method, readBodyAsync, async payload => HoldAsync is null ? Missing("Hold") : await HoldAsync(
                    GetControlDeviceId(payload), Get(payload, "expectedNumber") ?? Get(payload, "phone") ?? Get(payload, "number"),
                    Get(payload, "observedCallId") ?? Get(payload, "callId"))),
                "dtmf" => await RouteMutationAsync(method, readBodyAsync, async payload => DtmfAsync is null ? Missing("DTMF") : await DtmfAsync(
                    Get(payload, "digit") ?? string.Empty, GetControlDeviceId(payload),
                    Get(payload, "expectedNumber") ?? Get(payload, "phone") ?? Get(payload, "number"),
                    Get(payload, "observedCallId") ?? Get(payload, "callId"))),
                _ => Ok(new { ok = false, error = "Unknown endpoint.", endpoints = Endpoints() })
            };
        }
        catch (Exception ex)
        {
            _log?.Error("BRIDGE", $"Request failed: {ex}");
            return new BridgeCommandResult(500, new { ok = false, error = "Bridge request failed. Check engine logs." });
        }
    }

    private static async Task<BridgeCommandResult> RouteMutationAsync(
        string method,
        Func<Task<Dictionary<string, JsonElement>>> readBodyAsync,
        Func<Dictionary<string, JsonElement>, Task<object>> handle)
    {
        if (!string.Equals(method, "POST", StringComparison.OrdinalIgnoreCase))
            return new BridgeCommandResult(405, new { ok = false, error = "Use POST." });
        var payload = await readBodyAsync();
        return Ok(await handle(payload));
    }

    private static BridgeCommandResult Ok(object body) => new(200, body);

    private static object Missing(string name) => new { ok = false, error = $"{name} handler not configured." };

    private static string? GetControlDeviceId(Dictionary<string, JsonElement> payload)
    {
        // deviceId is already an exact native identity. Only the older
        // device selector alias accepts a device: prefix.
        var literal = Get(payload, "deviceId");
        if (literal is not null) return literal;
        var selector = Get(payload, "device");
        return selector?.StartsWith("device:", StringComparison.OrdinalIgnoreCase) == true ? selector[7..] : selector;
    }

    public static string? Get(Dictionary<string, JsonElement> payload, string name)
    {
        if (!payload.TryGetValue(name, out var value)) return null;
        return value.ValueKind switch
        {
            JsonValueKind.String => value.GetString(),
            JsonValueKind.Number => value.ToString(),
            JsonValueKind.True => "true",
            JsonValueKind.False => "false",
            _ => value.ToString()
        };
    }

    private static int ParseInt(string? value, int fallback)
        => int.TryParse(value, out var parsed) ? Math.Clamp(parsed, 1, 500) : fallback;
}

public sealed record BridgeCommandResult(int StatusCode, object Body);
