using System.Net.Http.Json;
using System.Text.Json;
using System.Diagnostics;

namespace PhoneEngine.Services;

/// <summary>Ordinary CRM sign-in for the current process. No machine registration or saved password.</summary>
public sealed class CrmRelaySession
{
    public string Token { get; }
    public string OrganizationId { get; }
    public DateTimeOffset? ExpiresAt { get; }

    public CrmRelaySession(string token, string organizationId, DateTimeOffset? expiresAt = null)
    {
        Token = token;
        OrganizationId = organizationId;
        ExpiresAt = expiresAt;
    }

    internal static Uri ApiBase(string relayUrl)
    {
        if (!Uri.TryCreate(relayUrl, UriKind.Absolute, out var uri) ||
            (uri.Scheme != "wss" && !(uri.Scheme == "ws" && uri.IsLoopback)) ||
            !string.IsNullOrEmpty(uri.UserInfo) || !string.IsNullOrEmpty(uri.Query) ||
            !string.IsNullOrEmpty(uri.Fragment) || !uri.AbsolutePath.TrimEnd('/').EndsWith("/phone/relay", StringComparison.Ordinal))
            throw new InvalidOperationException("Use a secure CRM phone relay URL (or loopback ws for local testing).");
        var path = uri.AbsolutePath.TrimEnd('/');
        return new UriBuilder(uri) { Scheme = uri.Scheme == "wss" ? "https" : "http", Port = uri.Port,
            Path = path[..(path.Length - "/phone/relay".Length)] + "/" }.Uri;
    }

    public static async Task<CrmRelaySession> SignInAsync(string relayUrl)
    {
        using var http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false })
            { BaseAddress = ApiBase(relayUrl), Timeout = TimeSpan.FromSeconds(15) };
        var handoff = Environment.GetEnvironmentVariable("AURORA_LOCAL_LAUNCHER_HANDOFF");
        using var request = new HttpRequestMessage(HttpMethod.Post, "auth/bridge/start")
        {
            Content = JsonContent.Create(new { kind = "phone" })
        };
        // Never forward a launcher proof to an arbitrary configured relay.
        if (http.BaseAddress is { Scheme: "http", Host: "127.0.0.1", Port: 18781, AbsolutePath: "/api/v1/" }
            && !string.IsNullOrWhiteSpace(handoff))
            request.Headers.Add("X-Aurora-Launcher-Proof", handoff);
        using var response = await http.SendAsync(request);
        response.EnsureSuccessStatusCode();
        using var start = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
        var id = start.RootElement.GetProperty("id").GetString();
        var secret = start.RootElement.GetProperty("secret").GetString();
        var url = start.RootElement.GetProperty("url").GetString()!;
        var code = start.RootElement.GetProperty("code").GetString();
        Console.WriteLine($"Approve your PhoneEngine connection in the CRM. Code: {code}");
        Console.WriteLine(url);
        if (Uri.TryCreate(url, UriKind.Absolute, out var browser) &&
            (browser.Scheme == "https" || (browser.Scheme == "http" && browser.IsLoopback)))
        {
            try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
            catch { Console.WriteLine("Open the CRM link in your browser."); }
        }
        var deadline = DateTimeOffset.UtcNow.AddMinutes(5);
        while (DateTimeOffset.UtcNow < deadline)
        {
            await Task.Delay(TimeSpan.FromSeconds(3));
            using var poll = await http.PostAsJsonAsync("auth/bridge/poll", new { id, secret });
            poll.EnsureSuccessStatusCode();
            using var result = JsonDocument.Parse(await poll.Content.ReadAsStringAsync());
            if (result.RootElement.TryGetProperty("pending", out var pending) && pending.GetBoolean()) continue;
            var token = result.RootElement.GetProperty("token").GetString();
            var organizationId = result.RootElement.GetProperty("organizationId").GetString();
            if (!string.IsNullOrWhiteSpace(token) && !string.IsNullOrWhiteSpace(organizationId)
                && result.RootElement.TryGetProperty("expiresAt", out var expiry)
                && expiry.TryGetDateTimeOffset(out var expiresAt) && expiresAt > DateTimeOffset.UtcNow)
                return new CrmRelaySession(token, organizationId, expiresAt);
            throw new InvalidOperationException("CRM did not approve the connection.");
        }
        throw new InvalidOperationException("CRM connection approval expired. Restart PhoneEngine to try again.");
    }
}
