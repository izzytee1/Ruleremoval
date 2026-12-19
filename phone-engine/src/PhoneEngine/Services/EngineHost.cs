using PhoneEngine.Models;

namespace PhoneEngine.Services;

public sealed class EngineHost : IDisposable
{
    private readonly DiagnosticLogger _log = new();
    private readonly BluetoothDiagnosticService _bluetooth;
    private readonly MapSessionClient _mapSession;
    private readonly HfpDialerClient _hfpDialer;
    private readonly PbapDataClient _pbapData;
    private readonly MessageHistoryStore _history;
    private readonly BridgeServer _bridge;
    private readonly RelayClient? _relay;
    private readonly CancellationTokenSource _cts = new();
    private readonly SemaphoreSlim _mapGate = new(1, 1);
    private readonly SemaphoreSlim _pbapGate = new(1, 1);
    private readonly SemaphoreSlim _hfpGate = new(1, 1);
    private readonly SemaphoreSlim _deviceRefreshGate = new(1, 1);
    private readonly object _stateGate = new();
    private int _hfpUserWaiters;
    private Task? _linkTask;
    private DateTimeOffset _lastInventoryRefresh = DateTimeOffset.MinValue;
    private long _linkEpoch;
    private string? _connectedPhoneSet;
    private readonly List<EngineMessage> _messages = new();
    private readonly List<ContactRecord> _contacts = new();
    private readonly List<CallHistoryRecord> _calls = new();
    private readonly Dictionary<string, int> _deviceSendCounts = new(StringComparer.OrdinalIgnoreCase);
    private int _roundRobinCursor;
    private string? _preferredDeviceId;
    private string? _dialAttemptId;
    private string? _dialAttemptDeviceId;
    private bool _disposed;

    /// <param name="relayUrl">
    /// When set, this engine also dials out to a cloud-hosted backend that
    /// cannot reach this machine directly (see <see cref="RelayClient"/>).
    /// Leaving it unset preserves today's local-only behavior exactly.
    /// </param>
    public EngineHost(string bridgeUrl = "http://127.0.0.1:8765/", string? relayUrl = null, CrmRelaySession? crmSession = null)
    {
        _bluetooth = new BluetoothDiagnosticService(_log);
        _mapSession = new MapSessionClient(_log, _bluetooth);
        _hfpDialer = new HfpDialerClient(_log, _bluetooth);
        _pbapData = new PbapDataClient(_log, _bluetooth);
        var dataFolder = Environment.GetEnvironmentVariable("PHONE_ENGINE_DATA_DIR");
        _history = new MessageHistoryStore(_log, string.IsNullOrWhiteSpace(dataFolder) ? null : Path.Combine(dataFolder, "Data"));
        _bridge = new BridgeServer(_log, bridgeUrl, string.IsNullOrWhiteSpace(dataFolder) ? null : dataFolder);
        _relay = string.IsNullOrWhiteSpace(relayUrl) ? null : new RelayClient(_log, _bridge.Router, relayUrl, crmSession ?? throw new ArgumentException("CRM sign-in required for relay"));

        _messages.AddRange(SortMessages(_history.Load()));
        WireBridge();
    }

    public string BridgeUrl => _bridge.Url;
    public string TokenFilePath => _bridge.TokenFilePath;

    public async Task StartAsync()
    {
        await RefreshDevicesCoreAsync();
        _bridge.Start();
        _relay?.Start();
        await SyncConnectedPhoneDataAsync();
        _linkTask = MaintainSelectedPhoneLinkAsync(_cts.Token);
        _log.Info("ENGINE", "Headless phone engine started.");
    }

    private void WireBridge()
    {
        _bridge.HealthAsync = HealthAsync;
        _bridge.DevicesAsync = DevicesAsync;
        _bridge.RefreshDevicesAsync = RefreshDevicesAsync;
        _bridge.MessagesAsync = MessagesAsync;
        _bridge.RefreshInboxAsync = RefreshInboxAsync;
        _bridge.ContactsAsync = ContactsAsync;
        _bridge.RefreshContactsAsync = mode => RefreshPbapAsync(mode, includeContacts: true, includeCalls: false);
        _bridge.CallsAsync = CallsAsync;
        _bridge.RefreshCallsAsync = mode => RefreshPbapAsync(mode, includeContacts: false, includeCalls: true);
        _bridge.SendSmsAsync = SendSmsAsync;
        _bridge.CallAsync = CallAsync;
        _bridge.HandsetCallStateAsync = HandsetCallStateAsync;
        _bridge.AnswerAsync = AnswerAsync;
        _bridge.DeclineAsync = DeclineAsync;
        _bridge.HangupAsync = HangupAsync;
        _bridge.HoldAsync = HoldAsync;
        _bridge.DtmfAsync = DtmfAsync;
    }

    private Task<object> HealthAsync()
    {
        int messageCount, contactCount, callCount;
        lock (_stateGate)
        {
            messageCount = _messages.Count;
            contactCount = _contacts.Count;
            callCount = _calls.Count;
        }
        return Task.FromResult<object>(new
        {
            ok = true,
            service = "Phone Engine Bridge",
            bridge = BridgeUrl,
            authRequired = true,
            mapConnected = _mapSession.ObexConnected,
            rfcommConnected = _mapSession.RfcommConnected,
            hfpConnected = _hfpDialer.IsConnected,
            messageCount,
            contactCount,
            callCount
        });
    }

    private async Task<object> DevicesAsync()
    {
        await RefreshDevicesCoreAsync();
        return BuildDeviceSnapshot();
    }

    private async Task<object> RefreshDevicesAsync()
    {
        await RefreshDevicesCoreAsync();
        await SyncConnectedPhoneDataAsync();
        return BuildDeviceSnapshot();
    }

    private async Task SyncConnectedPhoneDataAsync()
    {
        var devices = _bluetooth.CurrentDevices
            .Where(IsLikelyMobilePhone)
            .Where(IsConnectedDevice)
            .OrderBy(d => d.Name, StringComparer.OrdinalIgnoreCase)
            .ThenBy(d => d.Id, StringComparer.OrdinalIgnoreCase)
            .ToArray();
        foreach (var device in devices)
        {
            try
            {
                // MAP supplies both inbox and sent threads; the existing
                // history store deduplicates handles and reconciles local sends.
                await RefreshInboxAsync(250, $"device:{device.Id}");
            }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                _log.Warn("MESSAGES", $"Automatic message sync for {device.Name} failed: {ex.Message}");
            }
            try
            {
                // PBAP supplies contacts and call history without exposing raw
                // Bluetooth packet bodies to logs or the relay.
                await RefreshPbapAsync($"device:{device.Id}", includeContacts: true, includeCalls: true);
            }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                _log.Warn("PBAP", $"Automatic contacts/call-history sync for {device.Name} failed: {ex.Message}");
            }
        }
    }

    private async Task RefreshDevicesCoreAsync()
    {
        await _deviceRefreshGate.WaitAsync(_cts.Token);
        try
        {
            await _bluetooth.RefreshPairedDevicesAsync(_cts.Token);
            lock (_stateGate)
            {
                var preferredExists = _preferredDeviceId is not null && _bluetooth.CurrentDevices.Any(d => d.Id.Equals(_preferredDeviceId, StringComparison.OrdinalIgnoreCase));
                if (!preferredExists)
                {
                    _preferredDeviceId = _bluetooth.CurrentDevices
                        .Where(IsLikelyMobilePhone)
                        .OrderByDescending(IsConnectedDevice)
                        .ThenBy(d => d.Name, StringComparer.OrdinalIgnoreCase)
                        .Select(d => d.Id)
                        .FirstOrDefault();
                }
            }
        }
        finally { _deviceRefreshGate.Release(); }
    }

    private object BuildDeviceSnapshot()
    {
        Dictionary<string, int> sendCounts;
        string? preferredDeviceId;
        int roundRobinCursor;
        lock (_stateGate)
        {
            sendCounts = new Dictionary<string, int>(_deviceSendCounts, StringComparer.OrdinalIgnoreCase);
            preferredDeviceId = _preferredDeviceId;
            roundRobinCursor = _roundRobinCursor;
        }
        var devices = _bluetooth.CurrentDevices
            .Where(IsLikelyMobilePhone)
            .OrderByDescending(IsConnectedDevice)
            .ThenBy(d => d.Name, StringComparer.OrdinalIgnoreCase)
            .Select((d, index) => new
            {
                index,
                d.Name,
                d.Id,
                d.BluetoothAddress,
                d.BluetoothConnectionStatus,
                d.EffectiveIsPaired,
                selected = string.Equals(preferredDeviceId, d.Id, StringComparison.OrdinalIgnoreCase),
                sendCount = sendCounts.GetValueOrDefault(d.Id)
            })
            .ToArray();
        return new { ok = true, deviceCount = devices.Length, devices, roundRobinCursor };
    }

    private Task<object> MessagesAsync(int limit, string? deviceMode)
    {
        // An explicit handset must be filtered before the recent-history limit.
        // Unqualified reads retain the existing whole-bridge cache behavior.
        var deviceId = string.IsNullOrEmpty(deviceMode) || deviceMode == "all" ? null :
            deviceMode.StartsWith("device:", StringComparison.Ordinal) ? deviceMode["device:".Length..] : deviceMode;
        EngineMessage[] rows;
        if (deviceId is not null)
            rows = SelectMessageRows(_history.Load(limit, deviceId), limit, deviceId);
        else
            lock (_stateGate) rows = SelectMessageRows(_messages, limit, null);
        return Task.FromResult<object>(new { ok = true, deviceId, count = rows.Length, messages = rows.Select(ToBridgeMessage).ToArray() });
    }

    private async Task<object> RefreshInboxAsync(int limit, string? deviceMode)
    {
        await _mapGate.WaitAsync(_cts.Token);
        try
        {
            var device = await SelectDeviceAsync(deviceMode, updateSelection: false);
            if (device is null) return new { ok = false, error = "No connected mobile phone device available." };
            await EnsureMapSessionForDeviceAsync(device);

            const int syncLimit = 250;
            var inbox = await ListMessageHandlesPagedAsync("telecom/msg/inbox", syncLimit, _cts.Token);
            IReadOnlyList<MessageListingEntry> sent;
            try { sent = await ListMessageHandlesPagedAsync("telecom/msg/sent", syncLimit, _cts.Token); }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                _log.Warn("MESSAGES", $"Sent-folder listing unavailable: {ex.Message}");
                sent = Array.Empty<MessageListingEntry>();
            }

            var fresh = new List<EngineMessage>();
            foreach (var item in MergeMessageHandles(inbox, sent, syncLimit))
            {
                _cts.Token.ThrowIfCancellationRequested();
                var before = _mapSession.PacketLogSequence;
                PacketLogEntry? result = null;
                string body = string.Empty;

                for (var attempt = 1; attempt <= 2; attempt++)
                {
                    try
                    {
                        if (!_mapSession.ObexConnected)
                        {
                            await EnsureMapSessionForDeviceAsync(device);
                            await _mapSession.SetMapFolderPathAsync(item.Folder.Equals("Sent", StringComparison.OrdinalIgnoreCase) ? "telecom/msg/sent" : "telecom/msg/inbox", _cts.Token);
                        }
                        result = await _mapSession.ReadMessageAsync(item.Handle, _cts.Token);
                        body = CollectResponseBody(_mapSession.PacketLogSince(before));
                        if (result.Success && !string.IsNullOrWhiteSpace(body)) break;
                    }
                    catch (Exception ex) when (ex is not OperationCanceledException)
                    {
                        _log.Warn("MESSAGES", $"Read {item.Handle} attempt {attempt} failed: {ex.Message}");
                    }

                    if (attempt == 1)
                    {
                        try
                        {
                            await ReconnectMapSessionForDeviceAsync(device);
                            await _mapSession.SetMapFolderPathAsync(item.Folder.Equals("Sent", StringComparison.OrdinalIgnoreCase) ? "telecom/msg/sent" : "telecom/msg/inbox", _cts.Token);
                            before = _mapSession.PacketLogSequence;
                        }
                        catch (Exception ex) when (ex is not OperationCanceledException)
                        {
                            _log.Warn("MESSAGES", $"Reconnect for {item.Handle} failed: {ex.Message}");
                        }
                    }
                }

                if (result is null || !result.Success || string.IsNullOrWhiteSpace(body)) continue;
                var parsed = MessageParser.ParseBMessage(body);
                var originator = parsed.GetValueOrDefault("originator_tel", parsed.GetValueOrDefault("tel", string.Empty));
                var recipient = parsed.GetValueOrDefault("recipient_tel", string.Empty);
                fresh.Add(new EngineMessage
                {
                    Handle = item.Handle,
                    Folder = item.Folder,
                    DeviceId = device.Id,
                    DeviceName = device.Name,
                    Type = parsed.GetValueOrDefault("type", item.Type),
                    Status = parsed.GetValueOrDefault("status", string.Empty),
                    From = parsed.GetValueOrDefault("from", originator),
                    To = parsed.GetValueOrDefault("to", recipient),
                    Date = string.IsNullOrWhiteSpace(parsed.GetValueOrDefault("date", string.Empty)) ? item.DateTime : parsed.GetValueOrDefault("date", string.Empty),
                    Subject = parsed.GetValueOrDefault("subject", string.Empty),
                    Body = parsed.GetValueOrDefault("body", string.Empty),
                    RawBMessage = body,
                    Parsed = parsed,
                    Result = "Read from phone"
                });
            }

            // Accepted evidence may be older than the startup cache. Match
            // it from the persistent store, scoped to this exact handset.
            var knownMessages = _history.KnownMessageKeys(device.Id);
            var notifyInbox = PhoneSyncSignals.HasNewInbox(knownMessages, fresh.Select(row => (row.Folder, row.Handle)));
            var reconciled = _history.LoadPendingSent(device.Id)
                .Where(existing => IsReconciledProvisional(existing, fresh)).ToArray();
            _history.Reconcile(fresh, reconciled);

            lock (_stateGate)
            {
                foreach (var confirmed in reconciled)
                    _deviceSendCounts[confirmed.DeviceId] = _deviceSendCounts.GetValueOrDefault(confirmed.DeviceId) + 1;
                var reconciledKeys = reconciled.Select(row => (row.DeviceId, row.Folder, row.Handle)).ToHashSet();
                var keep = _messages.Where(existing => !reconciledKeys.Contains((existing.DeviceId, existing.Folder, existing.Handle))).ToList();
                keep.AddRange(fresh);
                _messages.Clear();
                _messages.AddRange(DeduplicateMessages(keep));
            }

            var responseRows = SelectMessageRows(_history.Load(limit, device.Id), limit, device.Id);
            if (notifyInbox)
            {
                PublishEngineEvent("sms.synced", new Dictionary<string, object?>
                {
                    ["deviceId"] = device.Id,
                    ["deviceName"] = device.Name
                });
            }
            return new { ok = true, device = device.Name, deviceId = device.Id, count = responseRows.Length, messages = responseRows.Select(ToBridgeMessage).ToArray() };
        }
        finally
        {
            _mapGate.Release();
        }
    }

    private Task<object> ContactsAsync()
    {
        ContactRecord[] rows;
        lock (_stateGate) rows = _contacts.OrderBy(c => c.Name, StringComparer.OrdinalIgnoreCase).ToArray();
        return Task.FromResult<object>(new { ok = true, count = rows.Length, contacts = rows });
    }

    private Task<object> CallsAsync(string? deviceMode)
    {
        // An explicit handset must be filtered before the listing is returned.
        // Unqualified reads retain the existing whole-bridge cache behavior.
        var deviceId = string.IsNullOrEmpty(deviceMode) || deviceMode == "all" ? null :
            deviceMode.StartsWith("device:", StringComparison.Ordinal) ? deviceMode["device:".Length..] : deviceMode;
        CallHistoryRecord[] rows;
        lock (_stateGate) rows = _calls.OrderByDescending(c => ParseTimestamp(c.Timestamp) ?? DateTimeOffset.MinValue).ToArray();
        if (deviceId is not null)
            rows = rows.Where(c => c.DeviceId.Equals(deviceId, StringComparison.OrdinalIgnoreCase)).ToArray();
        return Task.FromResult<object>(new { ok = true, deviceId, count = rows.Length, calls = rows });
    }

    private async Task<object> RefreshPbapAsync(string? deviceMode, bool includeContacts, bool includeCalls)
    {
        await _pbapGate.WaitAsync(_cts.Token);
        try
        {
            var device = await SelectDeviceAsync(deviceMode, updateSelection: false);
            if (device is null) return new { ok = false, error = "No connected mobile phone device available." };
            var result = await _pbapData.SyncAsync(device, 250, includeContacts, includeCalls, _cts.Token);
            lock (_stateGate)
            {
                if (includeContacts)
                {
                    _contacts.RemoveAll(c => c.DeviceId.Equals(device.Id, StringComparison.OrdinalIgnoreCase));
                    _contacts.AddRange(result.Contacts);
                }
                if (includeCalls)
                {
                    _calls.RemoveAll(c => c.DeviceId.Equals(device.Id, StringComparison.OrdinalIgnoreCase));
                    _calls.AddRange(result.Calls);
                    _calls.Sort((a, b) => Nullable.Compare(ParseTimestamp(b.Timestamp), ParseTimestamp(a.Timestamp)));
                }
            }
            return new { ok = true, device = device.Name, deviceId = device.Id, contacts = result.Contacts.Count, calls = result.Calls.Count };
        }
        finally
        {
            _pbapGate.Release();
        }
    }

    private async Task<object> SendSmsAsync(string phone, string message, string? deviceMode)
    {
        if (string.IsNullOrWhiteSpace(phone)) return new { ok = false, error = "phone is required" };
        if (string.IsNullOrWhiteSpace(message)) return new { ok = false, error = "message is required" };
        await _mapGate.WaitAsync(_cts.Token);
        try
        {
            var device = await SelectDeviceAsync(deviceMode);
            if (device is null) return new { ok = false, error = "No connected mobile phone device available." };
            await EnsureMapSessionForDeviceAsync(device);
            var packet = await _mapSession.PushSmsAsync(phone, message, _cts.Token);
            EngineMessage? provisional = null;
            if (packet.Success)
            {
                provisional = new EngineMessage
                {
                    Handle = packet.MessageHandle is null ? $"local-sent-{Guid.NewGuid():N}" : $"local-sent-map-{packet.MessageHandle}",
                    Folder = "Sent",
                    DeviceId = device.Id,
                    DeviceName = device.Name,
                    Type = "SMS",
                    Status = "accepted-pending-sync",
                    To = phone,
                    Date = DateTimeOffset.Now.ToString("O"),
                    Body = message,
                    Result = "Accepted by phone; awaiting sent-folder reconciliation"
                };
                _history.Upsert(new[] { provisional });
                lock (_stateGate)
                {
                    _messages.Add(provisional);
                    var ordered = DeduplicateMessages(_messages).ToArray();
                    _messages.Clear();
                    _messages.AddRange(ordered);
                }
            }
            return new
            {
                ok = packet.Success,
                acceptedByPhone = packet.Success,
                providerHandle = packet.Success ? packet.MessageHandle : null,
                outcomeUnknown = !packet.Success && packet.Error is not null,
                device = device.Name,
                deviceId = device.Id,
                phoneMasked = CoreProtocolUtil.MaskPhone(phone),
                status = packet.Status,
                sentCountForDevice = SendCountFor(device.Id),
                outgoingMessage = provisional is null ? null : ToBridgeMessage(provisional)
            };
        }
        finally
        {
            _mapGate.Release();
        }
    }

    private async Task<object> CallAsync(string phone, string? deviceMode)
    {
        if (string.IsNullOrWhiteSpace(phone)) return new { ok = false, error = "phone is required" };
        if (!await TryEnterUserHfpAsync()) return new { ok = false, error = "Another HFP operation is already in progress." };
        try
        {
            var device = await SelectDeviceAsync(deviceMode);
            if (device is null) return new { ok = false, error = "No connected mobile phone device available." };
            if (!_hfpDialer.IsConnected || !string.Equals(_hfpDialer.ConnectedDeviceId, device.Id, StringComparison.OrdinalIgnoreCase))
            {
                await _hfpDialer.ConnectAsync(device, _cts.Token);
                await _hfpDialer.InitializeAsync(_cts.Token);
            }
            _dialAttemptId = null;
            _dialAttemptDeviceId = null;
            var response = await _hfpDialer.DialAsync(phone, _cts.Token);
            if (!IsHfpCommandConfirmed(response))
            {
                return new { ok = false, device = device.Name, deviceId = device.Id, phoneMasked = CoreProtocolUtil.MaskPhone(phone),
                    outcomeUnknown = !HfpResponseLines(response).Any(IsHfpFailureLine),
                    status = HfpResponseLines(response).Any(IsHfpFailureLine) ? "Call Rejected" : "Dial Outcome Unknown" };
            }
            // The dial acknowledgment is not handset call history. PBAP supplies history.
            _dialAttemptId = Guid.NewGuid().ToString("N");
            _dialAttemptDeviceId = device.Id;
            return new { ok = true, device = device.Name, deviceId = device.Id, phoneMasked = CoreProtocolUtil.MaskPhone(phone), status = "Dial Accepted", dialAttemptId = _dialAttemptId };
        }
        finally
        {
            ExitUserHfp();
        }
    }

    private async Task<object> HandsetCallStateAsync(string? deviceId)
    {
        if (string.IsNullOrWhiteSpace(deviceId))
            return new { ok = false, error = "Exact deviceId is required." };
        if (!await _hfpGate.WaitAsync(0))
            return new { ok = true, deviceId, state = "unknown" };
        try
        {
            // A status query must never displace another handset or initiate HFP pairing.
            if (!_hfpDialer.IsConnected || !string.Equals(_hfpDialer.ConnectedDeviceId, deviceId, StringComparison.Ordinal))
                return new { ok = true, deviceId, state = _hfpDialer.IsConnected ? "other_phone_linked" : "unknown" };
            var observed = await _hfpDialer.ObserveCallAsync(_cts.Token);
            return new { ok = true, deviceId, state = observed.State, number = observed.Number, observedCallId = observed.CallId, outgoing = observed.Outgoing,
                dialAttemptId = string.Equals(_dialAttemptDeviceId, deviceId, StringComparison.Ordinal) ? _dialAttemptId : null };
        }
        finally
        {
            _hfpGate.Release();
        }
    }

    private async Task<object> HangupAsync(string? deviceId, string? dialAttemptId, string? expectedNumber, string? observedCallId)
    {
        if (!await TryEnterUserHfpAsync()) return new { ok = false, error = "Another HFP operation is already in progress." };
        try
        {
            if (!_hfpDialer.IsConnected) return new { ok = false, error = "No active HFP connection." };
            var connectedDeviceId = _hfpDialer.ConnectedDeviceId ?? string.Empty;
            var requested = deviceId;
            // A caller that names a device must not end a call another phone is carrying.
            if (requested is not null && !connectedDeviceId.Equals(requested, StringComparison.Ordinal))
            {
                return new { ok = false, error = "The requested phone does not hold the active HFP call.", deviceId = connectedDeviceId };
            }
            // Check the attempt and the handset observation while holding the
            // same HFP gate as Dial: a stale CRM row cannot end a newer call.
            if (!string.IsNullOrWhiteSpace(dialAttemptId))
            {
                if (!string.Equals(_dialAttemptId, dialAttemptId, StringComparison.Ordinal) ||
                    !string.Equals(_dialAttemptDeviceId, connectedDeviceId, StringComparison.Ordinal))
                    return new { ok = false, error = "The requested dial attempt is no longer current.", deviceId = connectedDeviceId };
                var observed = await _hfpDialer.ObserveCallAsync(_cts.Token);
                if (observed.State == "idle" && !string.IsNullOrWhiteSpace(observedCallId))
                    return new { ok = true, status = "Already idle", deviceId = connectedDeviceId, dialAttemptId };
                if (!observed.Outgoing || observed.Number is null || string.IsNullOrWhiteSpace(expectedNumber) ||
                    CallPhoneKey(observed.Number) != CallPhoneKey(expectedNumber) ||
                    (observedCallId is not null && observed.CallId != observedCallId) ||
                    observed.State is not ("dialing" or "outgoing_ringing" or "active" or "held"))
                    return new { ok = false, error = "The current handset call does not match this CRM dial attempt.", deviceId = connectedDeviceId };
            }
            else if (!string.IsNullOrWhiteSpace(expectedNumber) || !string.IsNullOrWhiteSpace(observedCallId))
            {
                var observed = await _hfpDialer.ObserveCallAsync(_cts.Token);
                if (observed.State == "idle" && !string.IsNullOrWhiteSpace(observedCallId))
                    return new { ok = true, status = "Already idle", deviceId = connectedDeviceId, observedCallId };
                if (!MatchesObservedCall(observed, expectedNumber, observedCallId) ||
                    observed.State is not ("active" or "held" or "ringing"))
                    return new { ok = false, error = "The current handset call does not match this CRM call.", deviceId = connectedDeviceId };
            }
            var response = await _hfpDialer.HangUpAsync(_cts.Token);
            if (!IsHangupConfirmed(response))
                return new { ok = false, outcomeUnknown = !HfpResponseLines(response).Any(IsHfpFailureLine),
                    status = "Hangup Not Confirmed", deviceId = connectedDeviceId, dialAttemptId };
            var after = await _hfpDialer.ObserveCallAsync(_cts.Token);
            if (after.State != "idle")
                return new { ok = false, outcomeUnknown = true, status = "Hangup State Unknown", deviceId = connectedDeviceId, dialAttemptId };
            return new { ok = true, status = "Call Ended", deviceId = connectedDeviceId, dialAttemptId, observedCallId };
        }
        finally
        {
            ExitUserHfp();
        }
    }

    private async Task<object> AnswerAsync(string? deviceId, string? expectedNumber, string? observedCallId)
    {
        if (!await TryEnterUserHfpAsync()) return new { ok = false, error = "Another HFP operation is already in progress." };
        try
        {
            if (!_hfpDialer.IsConnected) return new { ok = false, error = "No active HFP connection." };
            var connectedDeviceId = _hfpDialer.ConnectedDeviceId ?? string.Empty;
            var requested = deviceId;
            if (requested is not null && !connectedDeviceId.Equals(requested, StringComparison.Ordinal))
                return new { ok = false, error = "The requested phone does not hold the incoming HFP call.", deviceId = connectedDeviceId };
            var before = await _hfpDialer.ObserveCallAsync(_cts.Token);
            if (!MatchesIncomingCaller(before, expectedNumber, observedCallId))
                return new { ok = false, error = IncomingCallerMismatch(before, expectedNumber, observedCallId), deviceId = connectedDeviceId };
            var response = await _hfpDialer.AnswerAsync(_cts.Token);
            if (!IsHfpCommandConfirmed(response))
                return new { ok = false, outcomeUnknown = !HfpResponseLines(response).Any(IsHfpFailureLine),
                    status = "Answer Not Confirmed", deviceId = connectedDeviceId };
            var after = await _hfpDialer.ObserveCallAsync(_cts.Token);
            if (!ConfirmAnswerTransition(before, after) || !MatchesIncomingCaller(before, expectedNumber, observedCallId))
                return new { ok = false, outcomeUnknown = true, status = "Answer State Unknown", deviceId = connectedDeviceId };
            return IncomingControlAck("Call Answered", connectedDeviceId, after.Number ?? before.Number, after.CallId ?? before.CallId);
        }
        finally { ExitUserHfp(); }
    }

    private async Task<object> DeclineAsync(string? deviceId, string? expectedNumber, string? observedCallId)
    {
        if (!await TryEnterUserHfpAsync()) return new { ok = false, error = "Another HFP operation is already in progress." };
        try
        {
            if (!_hfpDialer.IsConnected) return new { ok = false, error = "No active HFP connection." };
            var connectedDeviceId = _hfpDialer.ConnectedDeviceId ?? string.Empty;
            var requested = deviceId;
            if (requested is not null && !connectedDeviceId.Equals(requested, StringComparison.Ordinal))
                return new { ok = false, error = "The requested phone does not hold the incoming HFP call.", deviceId = connectedDeviceId };
            var before = await _hfpDialer.ObserveCallAsync(_cts.Token);
            if (!MatchesIncomingCaller(before, expectedNumber, observedCallId))
                return new { ok = false, error = IncomingCallerMismatch(before, expectedNumber, observedCallId), deviceId = connectedDeviceId };
            var response = await _hfpDialer.DeclineAsync(_cts.Token);
            if (!IsHangupConfirmed(response))
                return new { ok = false, outcomeUnknown = !HfpResponseLines(response).Any(IsHfpFailureLine),
                    status = "Decline Not Confirmed", deviceId = connectedDeviceId };
            var after = await _hfpDialer.ObserveCallAsync(_cts.Token);
            if (after.State != "idle")
                return new { ok = false, outcomeUnknown = true, status = "Decline State Unknown", deviceId = connectedDeviceId };
            return IncomingControlAck("Call Declined", connectedDeviceId, before.Number, before.CallId);
        }
        finally { ExitUserHfp(); }
    }

    private async Task<object> HoldAsync(string? deviceId, string? expectedNumber, string? observedCallId)
    {
        if (!await TryEnterUserHfpAsync()) return new { ok = false, error = "Another HFP operation is already in progress." };
        try
        {
            if (!_hfpDialer.IsConnected) return new { ok = false, error = "No active HFP connection." };
            var connectedDeviceId = _hfpDialer.ConnectedDeviceId ?? string.Empty;
            var requested = deviceId;
            // Same guard as hangup: a caller naming a device must not toggle hold on a call another phone is carrying.
            if (requested is not null && !connectedDeviceId.Equals(requested, StringComparison.Ordinal))
            {
                return new { ok = false, error = "The requested phone does not hold the active HFP call.", deviceId = connectedDeviceId };
            }
            var before = await _hfpDialer.ObserveCallAsync(_cts.Token);
            if (before.State is not ("active" or "held") || string.IsNullOrWhiteSpace(before.CallId))
                return new { ok = false, error = "No single active or held handset call could be confirmed.", deviceId = connectedDeviceId };
            if (!MatchesObservedCall(before, expectedNumber, observedCallId))
                return new { ok = false, error = "The current handset call does not match this CRM call.", deviceId = connectedDeviceId };
            var response = await _hfpDialer.ToggleHoldAsync(_cts.Token);
            if (!IsHfpCommandConfirmed(response))
                return new { ok = false, outcomeUnknown = !HfpResponseLines(response).Any(IsHfpFailureLine),
                    status = "Hold Not Confirmed", deviceId = connectedDeviceId };
            var after = await _hfpDialer.ObserveCallAsync(_cts.Token);
            var held = ConfirmHoldTransition(before, after);
            if (held is null || !MatchesObservedCall(after, expectedNumber, observedCallId))
                return new { ok = false, outcomeUnknown = true, status = "Hold State Unknown", deviceId = connectedDeviceId };
            return new { ok = true, held = held.Value, status = held.Value ? "On Hold" : "Resumed", deviceId = connectedDeviceId,
                number = after.Number ?? before.Number ?? "", observedCallId = after.CallId ?? before.CallId ?? "" };
        }
        finally
        {
            ExitUserHfp();
        }
    }

    internal static bool? ConfirmHoldTransition(
        (string State, string? Number, string? CallId, bool Outgoing) before,
        (string State, string? Number, string? CallId, bool Outgoing) after)
    {
        if (!SameObservedCall(before, after))
            return null;
        return (before.State, after.State) switch
        {
            ("active", "held") => true,
            ("held", "active") => false,
            _ => null
        };
    }

    internal static bool IsObservedIncomingRing((string State, string? Number, string? CallId, bool Outgoing) call)
        => call.State == "ringing" && !call.Outgoing && !string.IsNullOrWhiteSpace(call.CallId);

    internal static bool MatchesIncomingCaller(
        (string State, string? Number, string? CallId, bool Outgoing) call,
        string? expectedNumber,
        string? observedCallId)
    {
        if (!IsObservedIncomingRing(call))
            return false;
        if (!string.IsNullOrWhiteSpace(observedCallId) &&
            !string.Equals(call.CallId, observedCallId, StringComparison.Ordinal))
            return false;
        if (!string.IsNullOrWhiteSpace(expectedNumber))
        {
            if (string.IsNullOrWhiteSpace(call.Number) ||
                CallPhoneKey(call.Number) != CallPhoneKey(expectedNumber))
                return false;
        }
        return true;
    }

    internal static bool MatchesObservedCall(
        (string State, string? Number, string? CallId, bool Outgoing) call,
        string? expectedNumber,
        string? observedCallId)
    {
        if (string.IsNullOrWhiteSpace(call.CallId) && string.IsNullOrWhiteSpace(call.Number))
            return false;
        if (!string.IsNullOrWhiteSpace(observedCallId) &&
            !string.Equals(call.CallId, observedCallId, StringComparison.Ordinal))
            return false;
        if (!string.IsNullOrWhiteSpace(expectedNumber))
        {
            if (string.IsNullOrWhiteSpace(call.Number) ||
                CallPhoneKey(call.Number) != CallPhoneKey(expectedNumber))
                return false;
        }
        return true;
    }

    private static string IncomingCallerMismatch(
        (string State, string? Number, string? CallId, bool Outgoing) call,
        string? expectedNumber,
        string? observedCallId)
    {
        if (!IsObservedIncomingRing(call))
            return "No single incoming handset call could be confirmed.";
        if (!string.IsNullOrWhiteSpace(observedCallId) &&
            !string.Equals(call.CallId, observedCallId, StringComparison.Ordinal))
            return "The ringing handset call does not match this CRM incoming call.";
        if (!string.IsNullOrWhiteSpace(expectedNumber) &&
            (string.IsNullOrWhiteSpace(call.Number) || CallPhoneKey(call.Number) != CallPhoneKey(expectedNumber)))
            return "The ringing caller does not match this CRM incoming call.";
        return "No single incoming handset call could be confirmed.";
    }

    private static object IncomingControlAck(string status, string deviceId, string? number, string? callId)
        => new { ok = true, status, deviceId, number = number ?? "", observedCallId = callId ?? "" };

    internal static bool ConfirmAnswerTransition(
        (string State, string? Number, string? CallId, bool Outgoing) before,
        (string State, string? Number, string? CallId, bool Outgoing) after)
        => IsObservedIncomingRing(before) && after.State == "active" && SameObservedCall(before, after);

    private static bool SameObservedCall(
        (string State, string? Number, string? CallId, bool Outgoing) before,
        (string State, string? Number, string? CallId, bool Outgoing) after)
        => !string.IsNullOrWhiteSpace(before.CallId) && before.CallId == after.CallId &&
            before.Outgoing == after.Outgoing &&
            (before.Number is null || (after.Number is not null && CallPhoneKey(before.Number) == CallPhoneKey(after.Number)));

    private async Task<object> DtmfAsync(string digit, string? deviceId, string? expectedNumber, string? observedCallId)
    {
        if (digit.Length != 1 || !"0123456789*#".Contains(digit[0]))
            return new { ok = false, error = "Invalid DTMF digit." };
        if (!await TryEnterUserHfpAsync()) return new { ok = false, error = "Another HFP operation is already in progress." };
        try
        {
            if (!_hfpDialer.IsConnected) return new { ok = false, error = "No active HFP connection." };
            var connectedDeviceId = _hfpDialer.ConnectedDeviceId ?? string.Empty;
            var requested = deviceId;
            if (string.IsNullOrWhiteSpace(requested) || !connectedDeviceId.Equals(requested, StringComparison.Ordinal))
                return new { ok = false, error = "The requested phone does not hold the active HFP call." };
            var before = await _hfpDialer.ObserveCallAsync(_cts.Token);
            if (before.State is not ("active" or "held") || string.IsNullOrWhiteSpace(before.CallId))
                return new { ok = false, error = "No single active or held handset call could be confirmed.", deviceId = connectedDeviceId };
            if (!MatchesObservedCall(before, expectedNumber, observedCallId))
                return new { ok = false, error = "The current handset call does not match this CRM call.", deviceId = connectedDeviceId };
            var confirmed = IsHfpCommandConfirmed(await _hfpDialer.SendDtmfAsync(digit, _cts.Token));
            if (!confirmed)
                return new { ok = false, status = "DTMF Not Confirmed", deviceId = connectedDeviceId };
            var after = await _hfpDialer.ObserveCallAsync(_cts.Token);
            if (after.State is not ("active" or "held") || !SameObservedCall(before, after) ||
                !MatchesObservedCall(after, expectedNumber, observedCallId))
                return new { ok = false, outcomeUnknown = true, status = "DTMF State Unknown", deviceId = connectedDeviceId };
            return new { ok = true, status = "DTMF Accepted", deviceId = connectedDeviceId,
                number = after.Number ?? before.Number ?? "", observedCallId = after.CallId ?? before.CallId ?? "" };
        }
        finally
        {
            ExitUserHfp();
        }
    }

    private async Task<bool> TryEnterUserHfpAsync()
    {
        Interlocked.Increment(ref _hfpUserWaiters);
        try
        {
            if (await _hfpGate.WaitAsync(TimeSpan.FromSeconds(5)))
                return true;
        }
        catch
        {
            Interlocked.Decrement(ref _hfpUserWaiters);
            throw;
        }
        Interlocked.Decrement(ref _hfpUserWaiters);
        return false;
    }

    private void ExitUserHfp()
    {
        _hfpGate.Release();
        Interlocked.Decrement(ref _hfpUserWaiters);
    }

    private async Task MaintainSelectedPhoneLinkAsync(CancellationToken ct)
    {
        var planner = new PhoneLinkPlanner();
        while (!ct.IsCancellationRequested && !_disposed)
        {
            try
            {
                await Task.Delay(TimeSpan.FromSeconds(4), ct);
                var epoch = _relay?.ConnectionEpoch ?? 0;
                if (epoch != _linkEpoch)
                {
                    // A new socket did not receive frames queued on the previous one.
                    planner.ResetAnnouncements();
                    _linkEpoch = epoch;
                }
                await MaintainSelectedPhoneLinkOnceAsync(planner, ct);
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch (Exception ex)
            {
                _log.Warn("HFP", $"Selected phone link maintenance failed: {ex.Message}");
            }
        }
    }

    private async Task MaintainSelectedPhoneLinkOnceAsync(PhoneLinkPlanner planner, CancellationToken ct)
    {
        var now = DateTimeOffset.UtcNow;
        var inventoryReliable = false;
        if (now - _lastInventoryRefresh >= TimeSpan.FromSeconds(15))
        {
            try
            {
                await RefreshDevicesCoreAsync();
                _lastInventoryRefresh = now;
                inventoryReliable = true;
            }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                _log.Warn("HFP", $"Paired phone refresh failed: {ex.Message}");
            }
        }

        string? desiredId;
        string connectedKey;
        lock (_stateGate)
        {
            var connected = _bluetooth.CurrentDevices
                .Where(IsLikelyMobilePhone)
                .Where(IsConnectedDevice)
                .Select(device => device.Id)
                .OrderBy(id => id, StringComparer.Ordinal)
                .ToArray();
            connectedKey = string.Join("\n", connected);
            desiredId = _preferredDeviceId is null
                ? null
                : connected.FirstOrDefault(id => id.Equals(_preferredDeviceId, StringComparison.OrdinalIgnoreCase));
        }
        if (inventoryReliable)
            AnnounceConnectedPhones(connectedKey);
        if (Volatile.Read(ref _hfpUserWaiters) > 0 || !await _hfpGate.WaitAsync(0, ct))
            return;
        try
        {
            if (Volatile.Read(ref _hfpUserWaiters) > 0)
                return;
            var linkedId = _hfpDialer.IsConnected ? _hfpDialer.ConnectedDeviceId : null;
            var decision = planner.Decide(now, desiredId, linkedId, linkedId is not null, commandBusy: false, inventoryReliable);
            switch (decision.Action)
            {
                case PhoneLinkAction.Connect:
                    var target = FindDevice(decision.DeviceId);
                    if (target is null)
                        return;
                    try
                    {
                        await _hfpDialer.ConnectAsync(target, ct);
                        await _hfpDialer.InitializeAsync(ct);
                        planner.NoteConnected();
                        await PublishHandsetObservationAsync(planner, target.Id, target.Name, ct);
                    }
                    catch (Exception ex) when (ex is not OperationCanceledException)
                    {
                        planner.NoteLinkFault(DateTimeOffset.UtcNow);
                        _log.Warn("HFP", $"Could not attach HFP for {target.Name}: {ex.Message}");
                    }
                    break;
                case PhoneLinkAction.Observe:
                    var observedId = decision.DeviceId ?? linkedId ?? string.Empty;
                    var observedDevice = FindDevice(observedId);
                    try
                    {
                        await PublishHandsetObservationAsync(planner, observedId, observedDevice?.Name ?? string.Empty, ct);
                    }
                    catch (Exception ex) when (ex is not OperationCanceledException)
                    {
                        planner.NoteLinkFault(DateTimeOffset.UtcNow);
                        _log.Warn("HFP", $"HFP observation failed: {ex.Message}");
                    }
                    break;
                case PhoneLinkAction.Release:
                    await _hfpDialer.DisconnectAsync();
                    planner.NoteReleased();
                    break;
            }
        }
        finally
        {
            _hfpGate.Release();
        }
    }

    private async Task PublishHandsetObservationAsync(PhoneLinkPlanner planner, string deviceId, string deviceName, CancellationToken ct)
    {
        var observed = await _hfpDialer.ObserveCallAsync(ct);
        var snapshot = new PhoneObservation(observed.State, observed.Number, observed.CallId, observed.Outgoing);
        planner.NoteObservation(snapshot);
        foreach (var evt in planner.PlanNotifications(deviceId, deviceName, snapshot))
        {
            if (PublishEngineEvent(evt.Name, evt.Data))
                planner.Commit(evt);
        }
    }

    private DeviceRecord? FindDevice(string? id)
        => id is null ? null : _bluetooth.CurrentDevices.FirstOrDefault(device => device.Id.Equals(id, StringComparison.Ordinal));

    private void AnnounceConnectedPhones(string connectedKey)
    {
        if (_connectedPhoneSet is null)
        {
            _connectedPhoneSet = connectedKey;
            return;
        }
        if (_connectedPhoneSet == connectedKey)
            return;
        var previous = _connectedPhoneSet;
        _connectedPhoneSet = connectedKey;
        if (!PublishEngineEvent("phone.changed", new Dictionary<string, object?>()))
            _connectedPhoneSet = previous;
    }

    private bool PublishEngineEvent(string name, IReadOnlyDictionary<string, object?> data)
    {
        if (_relay is null)
            return true;
        return _relay.TryPublishEvent(name, data);
    }

    private async Task<DeviceRecord?> SelectDeviceAsync(string? mode, bool updateSelection = true)
    {
        // Cached Windows inventory may outlive a disconnected or newly paired
        // handset. Refresh before opening a profile, not only on an empty cache.
        await RefreshDevicesCoreAsync();
        var connected = _bluetooth.CurrentDevices
            .Where(IsLikelyMobilePhone)
            .Where(IsConnectedDevice)
            .OrderBy(d => d.Name, StringComparer.OrdinalIgnoreCase)
            .ThenBy(d => d.Id, StringComparer.OrdinalIgnoreCase)
            .ToArray();
        if (connected.Length == 0) return null;

        lock (_stateGate)
        {
            var chosen = ResolveConnectedDevice(connected, mode, _preferredDeviceId, _roundRobinCursor);
            if (chosen is null || !updateSelection) return chosen;
            if (IsRoundRobinMode(mode))
                _roundRobinCursor = (_roundRobinCursor + 1) % connected.Length;
            _preferredDeviceId = chosen.Id;
            return chosen;
        }
    }

    private static bool IsRoundRobinMode(string? mode)
        => string.Equals(mode, "roundrobin", StringComparison.OrdinalIgnoreCase)
            || string.Equals(mode, "round-robin", StringComparison.OrdinalIgnoreCase);

    internal static DeviceRecord? ResolveConnectedDevice(DeviceRecord[] connected, string? mode, string? preferredDeviceId, int roundRobinCursor)
    {
        if (connected.Length == 0) return null;
        // A device: selector always names a literal handset, even if the
        // suffix resembles a routing mode. Never fall back for a missing ID.
        if (mode?.StartsWith("device:", StringComparison.OrdinalIgnoreCase) == true)
            return connected.FirstOrDefault(d => d.Id.Equals(mode[7..], StringComparison.OrdinalIgnoreCase));
        if (IsRoundRobinMode(mode))
            return connected[roundRobinCursor % connected.Length];
        if (string.IsNullOrWhiteSpace(mode) || string.Equals(mode, "selected", StringComparison.OrdinalIgnoreCase) || string.Equals(mode, "all", StringComparison.OrdinalIgnoreCase))
            return connected.FirstOrDefault(d => d.Id.Equals(preferredDeviceId, StringComparison.OrdinalIgnoreCase)) ?? connected[0];
        return connected.FirstOrDefault(d => d.Id.Equals(mode, StringComparison.OrdinalIgnoreCase));
    }

    private async Task EnsureMapSessionForDeviceAsync(DeviceRecord device)
    {
        if (_mapSession.RfcommConnected && !string.Equals(_mapSession.ConnectedDeviceId, device.Id, StringComparison.OrdinalIgnoreCase))
            await _mapSession.DisconnectAsync();
        if (!_mapSession.RfcommConnected) await _mapSession.ConnectMapRfcommAsync(device, _cts.Token);
        if (!_mapSession.RfcommConnected) throw new InvalidOperationException("MAP RFCOMM did not connect to the selected phone.");
        if (!_mapSession.ObexConnected)
        {
            try { await _mapSession.ObexConnectAsync(_cts.Token); }
            catch (Exception ex) when (ex is not OperationCanceledException) { _log.Warn("MAP", $"Primary OBEX connect failed: {ex.Message}"); }
        }
        if (!_mapSession.ObexConnected) await _mapSession.RunConnectProfilesAsync(device, _cts.Token);
        if (!_mapSession.ObexConnected) throw new InvalidOperationException("MAP OBEX did not respond for the selected phone.");
    }

    private async Task ReconnectMapSessionForDeviceAsync(DeviceRecord device)
    {
        await _mapSession.DisconnectAsync();
        await EnsureMapSessionForDeviceAsync(device);
    }

    private async Task<IReadOnlyList<MessageListingEntry>> ListMessageHandlesPagedAsync(string folder, int readLimit, CancellationToken ct)
    {
        await _mapSession.SetMapFolderPathAsync(folder, ct);
        var messages = new List<MessageListingEntry>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        const int requestSize = 250;
        var emptyPages = 0;
        var offset = 0;
        while (offset < readLimit && emptyPages < 2)
        {
            var page = await _mapSession.ListMessagesDetailedVariantAsync(
                $"Message Listing Folder={folder} Offset={offset} Count={requestSize}",
                ObexMapPacketBuilder.AppParams(
                    (0x01, ObexMapPacketBuilder.UInt16Value((ushort)requestSize)),
                    (0x02, ObexMapPacketBuilder.UInt16Value((ushort)offset)),
                    (0x13, new byte[] { 0xFF }),
                    (0x10, UInt32Value(0x0000FFFF))),
                ct);
            var newCount = 0;
            foreach (var message in page)
            {
                if (seen.Add(message.Handle))
                {
                    messages.Add(message);
                    newCount++;
                    if (messages.Count >= readLimit) break;
                }
            }
            if (page.Count == 0 || newCount == 0) emptyPages++; else emptyPages = 0;
            if (messages.Count >= readLimit) break;
            offset += Math.Max(1, page.Count);
        }
        return messages;
    }

    private static string CollectResponseBody(IEnumerable<PacketLogEntry> entries)
        => string.Concat(entries.Select(e => e.ResponseBodyText).Where(text => !string.IsNullOrWhiteSpace(text)));

    private static IReadOnlyList<(string Handle, string Folder, string DateTime, string Type)> MergeMessageHandles(
        IReadOnlyList<MessageListingEntry> inbox,
        IReadOnlyList<MessageListingEntry> sent,
        int limit)
    {
        var merged = new List<(string, string, string, string)>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var max = Math.Max(inbox.Count, sent.Count);
        for (var i = 0; i < max && merged.Count < limit; i++)
        {
            if (i < inbox.Count && seen.Add("Inbox|" + inbox[i].Handle)) merged.Add((inbox[i].Handle, "Inbox", inbox[i].DateTime, inbox[i].Type));
            if (merged.Count >= limit) break;
            if (i < sent.Count && seen.Add("Sent|" + sent[i].Handle)) merged.Add((sent[i].Handle, "Sent", sent[i].DateTime, sent[i].Type));
        }
        return merged;
    }

    private static IEnumerable<EngineMessage> DeduplicateMessages(IEnumerable<EngineMessage> messages)
        => SortMessages(messages.GroupBy(m => $"{m.DeviceId}|{m.Folder}|{m.Handle}", StringComparer.OrdinalIgnoreCase).Select(g => g.Last()));

    internal static EngineMessage[] SelectMessageRows(IEnumerable<EngineMessage> messages, int limit, string? deviceId)
        => SortMessages(deviceId is null ? messages : messages.Where(m => string.Equals(m.DeviceId, deviceId, StringComparison.Ordinal)))
            .Take(limit).ToArray();

    private static IEnumerable<EngineMessage> SortMessages(IEnumerable<EngineMessage> messages)
        => messages.OrderByDescending(m => ParseTimestamp(m.Date) ?? DateTimeOffset.MinValue).ThenByDescending(m => m.Handle, StringComparer.OrdinalIgnoreCase);

    internal static bool IsReconciledProvisional(EngineMessage existing, IReadOnlyList<EngineMessage> fresh)
    {
        const string prefix = "local-sent-map-";
        if (!existing.Handle.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) return false;
        return fresh.Any(item =>
            item.DeviceId.Equals(existing.DeviceId, StringComparison.OrdinalIgnoreCase) &&
            item.Folder.Equals("Sent", StringComparison.OrdinalIgnoreCase) &&
            item.Handle.Equals(existing.Handle[prefix.Length..], StringComparison.OrdinalIgnoreCase) &&
            NormalizePhone(item.To).Equals(NormalizePhone(existing.To), StringComparison.Ordinal));
    }

    private static object ToBridgeMessage(EngineMessage message) => new
    {
        message.Handle,
        message.Folder,
        message.DeviceId,
        message.DeviceName,
        message.Type,
        message.Status,
        message.From,
        message.To,
        message.Date,
        message.Subject,
        message.Body,
        Preview = message.Body.Length > 160 ? message.Body[..160] + "..." : message.Body
    };

    internal static DateTimeOffset? ParseTimestamp(string value)
    {
        if (string.IsNullOrWhiteSpace(value)) return null;
        var formats = new[]
        {
            "yyyyMMdd'T'HHmmss'Z'", "yyyyMMdd'T'HHmmss", "yyyyMMdd'T'HHmmsszzz", "yyyyMMddHHmmss",
            "yyyy-MM-dd'T'HH:mm:ss'Z'", "yyyy-MM-dd'T'HH:mm:sszzz", "M/d/yyyy h:mm:ss tt", "M/d/yyyy h:mm tt"
        };
        var trimmed = value.Trim();
        var styles = trimmed.EndsWith("Z", StringComparison.OrdinalIgnoreCase)
            ? System.Globalization.DateTimeStyles.AssumeUniversal
            : System.Globalization.DateTimeStyles.AssumeLocal;
        if (DateTimeOffset.TryParseExact(trimmed, formats, System.Globalization.CultureInfo.InvariantCulture, styles, out var exact)) return exact;
        return DateTimeOffset.TryParse(trimmed, System.Globalization.CultureInfo.InvariantCulture, styles, out var parsed) ? parsed : null;
    }

    private static bool IsLikelyMobilePhone(DeviceRecord device)
    {
        var name = device.Name;
        var markers = new[] { "iPhone", "Samsung", "Galaxy", "Android", "Pixel", "Motorola", "OnePlus", "Huawei", "Xiaomi", "Redmi", "OPPO", "Vivo", "Nokia", "Sony", "LG", "Honor", "Nothing Phone", "ASUS", "ZTE" };
        return markers.Any(marker => name.Contains(marker, StringComparison.OrdinalIgnoreCase));
    }

    private static bool IsConnectedDevice(DeviceRecord device)
        => string.Equals(device.BluetoothConnectionStatus, "Connected", StringComparison.OrdinalIgnoreCase);

    // Only a positive terminal acknowledgment proves command acceptance.
    // It does not prove the remote party answered the call.
    internal static bool IsHfpCommandConfirmed(string response)
        => HfpResponseLines(response).Any(line => line.Equals("OK", StringComparison.OrdinalIgnoreCase))
           && !HfpResponseLines(response).Any(IsHfpFailureLine);

    private static string[] HfpResponseLines(string response)
        => (response ?? string.Empty).Replace("\\r", "\r").Replace("\\n", "\n")
            .Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);

    private static bool IsHfpFailureLine(string line)
        => line.Equals("ERROR", StringComparison.OrdinalIgnoreCase)
           || line.StartsWith("+CME ERROR", StringComparison.OrdinalIgnoreCase)
           || line.StartsWith("+CMS ERROR", StringComparison.OrdinalIgnoreCase)
           || line.Equals("NO CARRIER", StringComparison.OrdinalIgnoreCase)
           || line.Equals("NO ANSWER", StringComparison.OrdinalIgnoreCase)
           || line.Equals("BUSY", StringComparison.OrdinalIgnoreCase);

    private static bool IsHangupConfirmed(string response)
        => IsHfpCommandConfirmed(response) || (HfpResponseLines(response).Any(line => line.Equals("NO CARRIER", StringComparison.OrdinalIgnoreCase))
            && !HfpResponseLines(response).Any(line => IsHfpFailureLine(line) && !line.Equals("NO CARRIER", StringComparison.OrdinalIgnoreCase)));

    private int SendCountFor(string deviceId)
    {
        lock (_stateGate) return _deviceSendCounts.GetValueOrDefault(deviceId);
    }

    private static string CallPhoneKey(string value)
    {
        var digits = NormalizePhone(value);
        return digits.Length == 11 && digits.StartsWith("1", StringComparison.Ordinal) ? digits[1..] : digits;
    }

    private static string NormalizePhone(string value) => new(value.Where(char.IsDigit).ToArray());

    private static byte[] UInt32Value(uint value)
        => new[] { (byte)(value >> 24), (byte)(value >> 16), (byte)(value >> 8), (byte)value };

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _cts.Cancel();
        try { _linkTask?.Wait(TimeSpan.FromSeconds(2)); }
        catch { /* Maintenance stops with the engine. */ }
        _relay?.Dispose();
        _bridge.Dispose();
        _mapSession.Dispose();
        _hfpDialer.Dispose();
        _bluetooth.Dispose();
        _mapGate.Dispose();
        _pbapGate.Dispose();
        _hfpGate.Dispose();
        _deviceRefreshGate.Dispose();
        _cts.Dispose();
    }
}
