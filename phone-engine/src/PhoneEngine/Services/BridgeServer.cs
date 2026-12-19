using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace PhoneEngine.Services;

public sealed class BridgeServer : IDisposable
{
    private readonly DiagnosticLogger _log;
    private readonly HttpListener _listener = new();
    private readonly CancellationTokenSource _cts = new();
    private readonly JsonSerializerOptions _jsonOptions = new(JsonSerializerDefaults.Web) { WriteIndented = true };
    private readonly string _token;
    private readonly BridgeCommandRouter _router;
    private Task? _loopTask;
    private bool _disposed;

    public string Url { get; }
    public string TokenFilePath { get; }
    public string Token => _token;

    /// <summary>
    /// The routing logic shared with <see cref="RelayClient"/>. EngineHost
    /// wires handlers onto this server's own Xxx properties as before; both
    /// transports read from this same router underneath.
    /// </summary>
    public BridgeCommandRouter Router => _router;

    public Func<Task<object>>? HealthAsync { get => _router.HealthAsync; set => _router.HealthAsync = value; }
    public Func<Task<object>>? DevicesAsync { get => _router.DevicesAsync; set => _router.DevicesAsync = value; }
    public Func<Task<object>>? RefreshDevicesAsync { get => _router.RefreshDevicesAsync; set => _router.RefreshDevicesAsync = value; }
    public Func<int, string?, Task<object>>? MessagesAsync { get => _router.MessagesAsync; set => _router.MessagesAsync = value; }
    public Func<int, string?, Task<object>>? RefreshInboxAsync { get => _router.RefreshInboxAsync; set => _router.RefreshInboxAsync = value; }
    public Func<Task<object>>? ContactsAsync { get => _router.ContactsAsync; set => _router.ContactsAsync = value; }
    public Func<string?, Task<object>>? RefreshContactsAsync { get => _router.RefreshContactsAsync; set => _router.RefreshContactsAsync = value; }
    public Func<string?, Task<object>>? CallsAsync { get => _router.CallsAsync; set => _router.CallsAsync = value; }
    public Func<string?, Task<object>>? RefreshCallsAsync { get => _router.RefreshCallsAsync; set => _router.RefreshCallsAsync = value; }
    public Func<string, string, string?, Task<object>>? SendSmsAsync { get => _router.SendSmsAsync; set => _router.SendSmsAsync = value; }
    public Func<string?, Task<object>>? HandsetCallStateAsync { get => _router.HandsetCallStateAsync; set => _router.HandsetCallStateAsync = value; }
    public Func<string, string?, Task<object>>? CallAsync { get => _router.CallAsync; set => _router.CallAsync = value; }
    public Func<string?, string?, string?, Task<object>>? AnswerAsync { get => _router.AnswerAsync; set => _router.AnswerAsync = value; }
    public Func<string?, string?, string?, Task<object>>? DeclineAsync { get => _router.DeclineAsync; set => _router.DeclineAsync = value; }
    public Func<string?, string?, string?, string?, Task<object>>? HangupAsync { get => _router.HangupAsync; set => _router.HangupAsync = value; }
    public Func<string?, string?, string?, Task<object>>? HoldAsync { get => _router.HoldAsync; set => _router.HoldAsync = value; }
    public Func<string, string?, string?, string?, Task<object>>? DtmfAsync { get => _router.DtmfAsync; set => _router.DtmfAsync = value; }

    /// <param name="tokenFolder">Overrides the default local-profile folder. Used by tests.</param>
    public BridgeServer(DiagnosticLogger log, string url = "http://127.0.0.1:8765/", string? tokenFolder = null)
    {
        _log = log;
        _router = new BridgeCommandRouter(log);
        Url = url.EndsWith('/') ? url : url + "/";
        var folder = tokenFolder ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PhoneEngine");
        Directory.CreateDirectory(folder);
        TokenFilePath = Path.Combine(folder, "bridge-token.txt");
        _token = LoadOrCreateToken(TokenFilePath);
    }

    public void Start()
    {
        if (_loopTask is not null) return;
        _listener.Prefixes.Add(Url);
        _listener.Start();
        _loopTask = Task.Run(ListenLoopAsync);
        _log.Info("BRIDGE", $"Local bridge listening on {Url}");
    }

    private async Task ListenLoopAsync()
    {
        while (!_cts.IsCancellationRequested)
        {
            try
            {
                var context = await _listener.GetContextAsync();
                _ = Task.Run(() => HandleAsync(context));
            }
            catch (ObjectDisposedException) { break; }
            catch (HttpListenerException) when (_cts.IsCancellationRequested) { break; }
            catch (Exception ex)
            {
                _log.Warn("BRIDGE", $"Listener warning: {ex.Message}");
                try { await Task.Delay(500, _cts.Token); }
                catch (OperationCanceledException) when (_cts.IsCancellationRequested) { break; }
            }
        }
    }

    private async Task HandleAsync(HttpListenerContext context)
    {
        try
        {
            var path = context.Request.Url?.AbsolutePath.Trim('/').ToLowerInvariant() ?? string.Empty;
            if (path is not ("" or "health") && !IsAuthorized(context.Request))
            {
                context.Response.StatusCode = 401;
                await WriteJsonAsync(context, new { ok = false, error = "Bridge authentication required." });
                return;
            }

            var query = context.Request.QueryString.AllKeys
                .Where(key => key is not null)
                .ToDictionary(key => key!, key => (string?)context.Request.QueryString[key]);
            var outcome = await _router.RouteAsync(path, context.Request.HttpMethod, query, () => ReadBodyJsonAsync(context.Request));
            context.Response.StatusCode = outcome.StatusCode;
            await WriteJsonAsync(context, outcome.Body);
        }
        catch (Exception ex)
        {
            _log.Error("BRIDGE", $"Request failed: {ex}");
            context.Response.StatusCode = 500;
            await WriteJsonAsync(context, new { ok = false, error = "Bridge request failed. Check engine logs." });
        }
    }

    private async Task<Dictionary<string, JsonElement>> ReadBodyJsonAsync(HttpListenerRequest request)
    {
        using var reader = new StreamReader(request.InputStream, request.ContentEncoding ?? Encoding.UTF8);
        var text = await reader.ReadToEndAsync();
        if (string.IsNullOrWhiteSpace(text)) return new Dictionary<string, JsonElement>(StringComparer.OrdinalIgnoreCase);
        return JsonSerializer.Deserialize<Dictionary<string, JsonElement>>(text, _jsonOptions)
            ?? new Dictionary<string, JsonElement>(StringComparer.OrdinalIgnoreCase);
    }

    private async Task WriteJsonAsync(HttpListenerContext context, object value)
    {
        context.Response.ContentType = "application/json; charset=utf-8";
        context.Response.Headers["Cache-Control"] = "no-store";
        var json = JsonSerializer.Serialize(value, _jsonOptions);
        var bytes = Encoding.UTF8.GetBytes(json);
        context.Response.ContentLength64 = bytes.Length;
        await context.Response.OutputStream.WriteAsync(bytes);
        context.Response.OutputStream.Close();
    }

    private bool IsAuthorized(HttpListenerRequest request)
    {
        var supplied = request.Headers["X-Phone-Engine-Token"];
        if (string.IsNullOrWhiteSpace(supplied))
        {
            var authorization = request.Headers["Authorization"];
            if (!string.IsNullOrWhiteSpace(authorization) && authorization.StartsWith("Bearer ", StringComparison.OrdinalIgnoreCase))
                supplied = authorization[7..].Trim();
        }
        if (string.IsNullOrWhiteSpace(supplied)) return false;

        var expectedBytes = Encoding.UTF8.GetBytes(_token);
        var suppliedBytes = Encoding.UTF8.GetBytes(supplied);
        return expectedBytes.Length == suppliedBytes.Length && CryptographicOperations.FixedTimeEquals(expectedBytes, suppliedBytes);
    }

    private static string LoadOrCreateToken(string path)
    {
        if (File.Exists(path))
        {
            var existing = File.ReadAllText(path).Trim();
            if (existing.Length >= 32) return existing;
        }
        var token = Convert.ToHexString(RandomNumberGenerator.GetBytes(32)).ToLowerInvariant();
        File.WriteAllText(path, token);
        return token;
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _cts.Cancel();
        try { _listener.Stop(); } catch { }
        _listener.Close();
        _cts.Dispose();
    }
}
