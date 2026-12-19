using System.Text;
using System.Text.RegularExpressions;
using PhoneEngine.Models;
using Windows.Networking.Sockets;
using Windows.Storage.Streams;

namespace PhoneEngine.Services;

public sealed class HfpDialerClient : IDisposable
{
    private readonly DiagnosticLogger _log;
    private readonly BluetoothDiagnosticService _bluetooth;
    private StreamSocket? _socket;
    private DataWriter? _writer;
    private DataReader? _reader;
    private string? _connectedDeviceId;
    private bool _disposed;

    public HfpDialerClient(DiagnosticLogger log, BluetoothDiagnosticService bluetooth)
    {
        _log = log;
        _bluetooth = bluetooth;
    }

    public bool IsConnected => _socket is not null && _writer is not null && _reader is not null;
    public string? ConnectedDeviceId => _connectedDeviceId;

    public async Task ConnectAsync(DeviceRecord device, CancellationToken ct)
    {
        ThrowIfDisposed();
        await DisconnectAsync();
        _log.Info("HFP", $"Connecting HFP Audio Gateway for {device.Name}.");

        using var service = await FindServiceAsync(device, ct);
        if (service is null)
        {
            throw new InvalidOperationException("HFP RFCOMM service not found for selected device.");
        }

        try
        {
            _socket = new StreamSocket();
            await CoreProtocolUtil.WithTimeout(_socket.ConnectAsync(
                service.ConnectionHostName,
                service.ConnectionServiceName,
                SocketProtectionLevel.BluetoothEncryptionAllowNullAuthentication).AsTask(ct), TimeSpan.FromSeconds(20), ct);

            _writer = new DataWriter(_socket.OutputStream);
            _reader = new DataReader(_socket.InputStream) { InputStreamOptions = InputStreamOptions.Partial };
            _connectedDeviceId = device.Id;
            _log.Info("HFP", $"HFP RFCOMM connected. ServiceId={service.ServiceId.Uuid}; Channel={service.ConnectionServiceName}");
        }
        catch
        {
            DisconnectCore();
            throw;
        }
    }

    private async Task<Windows.Devices.Bluetooth.Rfcomm.RfcommDeviceService?> FindServiceAsync(DeviceRecord device, CancellationToken ct)
    {
        foreach (var cacheMode in new[] { Windows.Devices.Bluetooth.BluetoothCacheMode.Uncached, Windows.Devices.Bluetooth.BluetoothCacheMode.Cached })
        {
            foreach (var serviceId in new[]
                     {
                         BluetoothServiceIds.HandsFreeAudioGateway,
                         BluetoothServiceIds.HandsFree,
                         BluetoothServiceIds.HeadsetAudioGateway
                     })
            {
                ct.ThrowIfCancellationRequested();
                var service = await _bluetooth.GetFirstRfcommServiceAsync(device, serviceId, ct, cacheMode);
                if (service is not null)
                {
                    _log.Info("HFP", $"RFCOMM service found. ServiceId={service.ServiceId.Uuid}; CacheMode={cacheMode}.");
                    return service;
                }
            }
        }

        return null;
    }

    public async Task<IReadOnlyList<string>> InitializeAsync(CancellationToken ct)
    {
        // Keep this sequence aligned with the July 20 HFP build that successfully placed
        // outbound calls from two separate phones. Do not reintroduce ATE0: the validated
        // iPhone path returns ERROR for that optional command even though calling works.
        var responses = new List<string>();
        responses.Add(await SendAtAsync("AT", ct));
        _log.Info("HFP", "AT handshake skipped: ATE0 is not required and this iPhone returns ERROR");
        responses.Add(await SendAtAsync("AT+BRSF=20", ct));
        responses.Add(await SendAtAsync("AT+CIND=?", ct));
        responses.Add(await SendAtAsync("AT+CIND?", ct));
        responses.Add(await SendAtAsync("AT+CMER=3,0,0,1", ct));
        return responses;
    }

    public async Task<string> DialAsync(string phoneNumber, CancellationToken ct)
    {
        var sanitized = SanitizeDialNumber(phoneNumber);
        if (string.IsNullOrWhiteSpace(sanitized))
        {
            throw new ArgumentException("Phone number is empty after sanitizing.", nameof(phoneNumber));
        }

        _log.Info("HFP", $"Dial command requested for {CoreProtocolUtil.MaskPhone(sanitized)}. Sending ATD command after explicit button click.");
        return await SendAtAsync($"ATD{sanitized};", ct, TimeSpan.FromSeconds(8));
    }

    public async Task<(string State, string? Number, string? CallId, bool Outgoing)> ObserveCallAsync(CancellationToken ct)
    {
        var response = await SendAtAsync("AT+CLCC", ct, TimeSpan.FromSeconds(3), redact: true);
        return ParseCallObservation(response);
    }

    internal static (string State, string? Number, string? CallId, bool Outgoing) ParseCallObservation(string response)
    {
        if (!EngineHost.IsHfpCommandConfirmed(response))
            return ("unknown", null, null, false);
        var lines = response.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
        var calls = lines.Where(line => line.StartsWith("+CLCC", StringComparison.OrdinalIgnoreCase)).ToArray();
        if (calls.Length == 0)
        {
            // Ring/caller-ID notifications mixed into a query with no
            // correlated CLCC row are not reliable evidence of idle.
            if (lines.Any(line => line.Equals("RING", StringComparison.OrdinalIgnoreCase)
                || line.StartsWith("+CLIP:", StringComparison.OrdinalIgnoreCase)))
                return ("unknown", null, null, false);
            return ("idle", null, null, false);
        }
        if (calls.Length != 1) return ("multiple", null, null, false);
        var row = Regex.Match(calls[0],
            @"^\+CLCC:\s*([1-9][0-9]{0,7})\s*,\s*([01])\s*,\s*([0-6])\s*,\s*0\s*,\s*[01](?:\s*,\s*""(\+?[0-9*#][0-9 ()*#-]{0,31})""\s*,\s*[0-9]+(?:\s*,.*)?)?\s*$",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
        if (!row.Success) return ("unknown", null, null, false);
        var state = row.Groups[3].Value switch
        {
            "0" => "active",
            "1" => "held",
            "2" => "dialing",
            "3" => "outgoing_ringing",
            "4" or "5" => "ringing",
            _ => "unknown",
        };
        var outgoing = row.Groups[2].Value == "0";
        if (state == "unknown" || (state == "ringing" && outgoing) ||
            ((state is "dialing" or "outgoing_ringing") && !outgoing))
            return ("unknown", null, null, false);
        return (state, row.Groups[4].Success ? row.Groups[4].Value : null, row.Groups[1].Value, outgoing);
    }

    public Task<string> AnswerAsync(CancellationToken ct)
    {
        _log.Info("HFP", "Incoming call answer requested. Sending ATA.");
        return SendAtAsync("ATA", ct, TimeSpan.FromSeconds(8));
    }

    public Task<string> DeclineAsync(CancellationToken ct)
    {
        _log.Info("HFP", "Incoming call decline requested. Sending AT+CHUP.");
        return SendAtAsync("AT+CHUP", ct, TimeSpan.FromSeconds(8));
    }

    public async Task<string> HangUpAsync(CancellationToken ct)
    {
        _log.Info("HFP", "Hang up requested. Sending AT+CHUP.");
        return await SendAtAsync("AT+CHUP", ct, TimeSpan.FromSeconds(8));
    }

    public async Task<string> ToggleHoldAsync(CancellationToken ct)
    {
        // AT+CHLD=2 is the standard command for placing the active call on
        // hold; with no second (waiting/held) call in play, real hands-free
        // kits commonly reuse the same command to resume it. Real per-model
        // behavior (does every paired phone actually toggle on the same
        // command?) is one more item for the Windows hardware checklist.
        _log.Info("HFP", "Hold toggle requested. Sending AT+CHLD=2.");
        return await SendAtAsync("AT+CHLD=2", ct, TimeSpan.FromSeconds(8));
    }

    internal static string BuildDtmfCommand(string digit)
    {
        if (digit.Length != 1 || !"0123456789*#".Contains(digit[0]))
            throw new ArgumentException("Invalid DTMF digit.", nameof(digit));
        return $"AT+VTS={digit}";
    }

    public Task<string> SendDtmfAsync(string digit, CancellationToken ct)
        => SendAtAsync(BuildDtmfCommand(digit), ct, TimeSpan.FromSeconds(8), redact: true);

    public Task DisconnectAsync()
    {
        DisconnectCore();
        return Task.CompletedTask;
    }

    private void DisconnectCore()
    {
        var reader = _reader;
        var writer = _writer;
        var socket = _socket;
        _reader = null;
        _writer = null;
        _socket = null;
        _connectedDeviceId = null;
        try { reader?.Dispose(); }
        finally
        {
            try
            {
                try { writer?.DetachStream(); }
                finally { writer?.Dispose(); }
            }
            finally { socket?.Dispose(); }
        }
    }

    private async Task<string> SendAtAsync(string command, CancellationToken ct, TimeSpan? receiveTimeout = null, bool redact = false)
    {
        EnsureConnected();
        var line = command.EndsWith("\r", StringComparison.Ordinal) ? command : command + "\r";
        var bytes = Encoding.ASCII.GetBytes(line);
        try
        {
            _writer!.WriteBytes(bytes);
            await CoreProtocolUtil.WithTimeout(_writer.StoreAsync().AsTask(ct), TimeSpan.FromSeconds(5), ct);
            await CoreProtocolUtil.WithTimeout(_writer.FlushAsync().AsTask(ct), TimeSpan.FromSeconds(5), ct);
            _log.Info("HFP", redact ? $"TX: {command.Split('=')[0]} (details redacted)" : $"TX: {command}");

            var response = await ReadAtResponseAsync(receiveTimeout ?? TimeSpan.FromSeconds(5), ct);
            _log.Info("HFP", redact ? "RX: AT response details redacted" : $"RX: {response.Replace("\r", "\\r").Replace("\n", "\\n")}");
            return response;
        }
        catch
        {
            // A broken write/read leaves command acceptance unknown. Drop the
            // stream so a later independent command can reconnect; never replay.
            DisconnectCore();
            throw;
        }
    }

    private async Task<string> ReadAtResponseAsync(TimeSpan timeout, CancellationToken ct)
    {
        EnsureConnected();
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
        deadline.CancelAfter(timeout);
        var response = new StringBuilder();
        var line = new StringBuilder();
        try
        {
            while (response.Length < 8192)
            {
                var loaded = await _reader!.LoadAsync(1).AsTask(deadline.Token);
                if (loaded == 0) break;
                var next = (char)_reader.ReadByte();
                response.Append(next);
                if (next is not ('\r' or '\n'))
                {
                    line.Append(next);
                    continue;
                }
                var value = line.ToString().Trim().ToUpperInvariant();
                line.Clear();
                if (value is "OK" or "ERROR" or "NO CARRIER" or "NO ANSWER" or "BUSY" ||
                    value.StartsWith("+CME ERROR", StringComparison.Ordinal) ||
                    value.StartsWith("+CMS ERROR", StringComparison.Ordinal))
                    return response.ToString().Trim();
            }
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested) { }
        // Without a complete terminal response a late frame could be mistaken
        // for the next command's acknowledgment. Close the ambiguous stream.
        DisconnectCore();
        return "<no complete response>";
    }

    private void EnsureConnected()
    {
        if (!IsConnected) throw new InvalidOperationException("HFP is not connected.");
    }

    private static string SanitizeDialNumber(string value)
    {
        var allowed = value.Where(ch => char.IsDigit(ch) || ch == '+' || ch == '*' || ch == '#').ToArray();
        return new string(allowed);
    }

    private void ThrowIfDisposed()
    {
        if (_disposed) throw new ObjectDisposedException(nameof(HfpDialerClient));
    }

    public void Dispose()
    {
        if (_disposed) return;
        DisconnectCore();
        _disposed = true;
    }
}
