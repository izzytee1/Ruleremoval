namespace PhoneEngine.Services;

internal readonly record struct PhoneObservation(string State, string? Number, string? CallId, bool Outgoing);

internal readonly record struct PhoneEvent(string Name, IReadOnlyDictionary<string, object?> Data);

internal enum PhoneLinkAction { None, Connect, Observe, Release }

internal readonly record struct PhoneLinkDecision(PhoneLinkAction Action, string? DeviceId);

/// <summary>
/// Decides when the already-paired preferred phone should hold the HFP socket,
/// and which relay notifications a new observation actually justifies.
/// It never places, answers, or replays a call, and it never substitutes another handset.
/// </summary>
internal sealed class PhoneLinkPlanner
{
    private static readonly HashSet<string> KnownStates = new(StringComparer.Ordinal)
    {
        "idle", "active", "held", "dialing", "outgoing_ringing", "ringing"
    };

    private DateTimeOffset _retryNotBefore = DateTimeOffset.MinValue;
    private int _failures;
    private string? _lastState;
    private bool _announcedRing;
    private string? _announcedCallId;
    private string? _announcedNumber;
    private string? _announcedRingDeviceId;
    private bool? _announcedActive;
    private bool? _announcedHeld;
    private int? _announcedSetup;
    private string? _announcedStateDeviceId;

    public bool CallMayBeUp => _lastState is "active" or "held" or "ringing" or "dialing" or "outgoing_ringing";

    public void ResetAnnouncements()
    {
        _announcedRing = false;
        _announcedCallId = null;
        _announcedNumber = null;
        _announcedRingDeviceId = null;
        _announcedActive = null;
        _announcedHeld = null;
        _announcedSetup = null;
        _announcedStateDeviceId = null;
    }

    public void NoteObservation(PhoneObservation observed)
    {
        if (KnownStates.Contains(observed.State))
            _lastState = observed.State;
    }

    public void NoteConnected()
    {
        _failures = 0;
        _retryNotBefore = DateTimeOffset.MinValue;
    }

    public void NoteReleased()
    {
        _lastState = null;
        ResetAnnouncements();
    }

    public void NoteLinkFault(DateTimeOffset now)
    {
        _failures = Math.Min(_failures + 1, 6);
        var seconds = Math.Min(60, 1 << _failures);
        _retryNotBefore = now.AddSeconds(seconds);
    }

    public PhoneLinkDecision Decide(
        DateTimeOffset now,
        string? desiredDeviceId,
        string? linkedDeviceId,
        bool linkUp,
        bool commandBusy,
        bool inventoryReliable)
    {
        if (commandBusy)
            return new PhoneLinkDecision(PhoneLinkAction.None, null);
        if (string.IsNullOrEmpty(desiredDeviceId))
        {
            if (!linkUp || !inventoryReliable)
                return new PhoneLinkDecision(PhoneLinkAction.None, null);
            if (CallMayBeUp)
                return new PhoneLinkDecision(PhoneLinkAction.Observe, linkedDeviceId);
            return new PhoneLinkDecision(PhoneLinkAction.Release, null);
        }

        var onDesired = linkUp && string.Equals(linkedDeviceId, desiredDeviceId, StringComparison.Ordinal);
        if (onDesired)
            return new PhoneLinkDecision(PhoneLinkAction.Observe, desiredDeviceId);
        // A live call keeps the socket it already has. Switching would hang up the wrong phone.
        if (linkUp && CallMayBeUp)
            return new PhoneLinkDecision(PhoneLinkAction.Observe, linkedDeviceId);
        if (now < _retryNotBefore)
            return new PhoneLinkDecision(PhoneLinkAction.None, null);
        return new PhoneLinkDecision(PhoneLinkAction.Connect, desiredDeviceId);
    }

    public IReadOnlyList<PhoneEvent> PlanNotifications(string deviceId, string deviceName, PhoneObservation observed)
    {
        var events = new List<PhoneEvent>();
        var incoming = observed.State == "ringing"
            && !observed.Outgoing
            && !string.IsNullOrWhiteSpace(observed.CallId);
        if (incoming)
        {
            var same = _announcedRing
                && _announcedCallId == observed.CallId
                && _announcedRingDeviceId == deviceId;
            if (!same)
            {
                if (_announcedRing)
                    events.Add(Incoming(_announcedRingDeviceId ?? deviceId, deviceName, _announcedNumber, false, _announcedCallId));
                events.Add(Incoming(deviceId, deviceName, observed.Number, true, observed.CallId));
            }
        }
        else if (_announcedRing
            && observed.State is "idle" or "active" or "held"
            && _announcedRingDeviceId == deviceId
            && (observed.State == "idle" || _announcedCallId == observed.CallId))
        {
            events.Add(Incoming(deviceId, deviceName, _announcedNumber, false, _announcedCallId));
        }

        if (observed.State is "active" or "held" or "dialing" or "outgoing_ringing" or "ringing" or "idle")
        {
            var active = observed.State == "active";
            var held = observed.State == "held";
            var setup = observed.State is "dialing" or "outgoing_ringing" or "ringing" ? 1 : 0;
            var changed = _announcedActive != active
                || _announcedHeld != held
                || _announcedSetup != setup
                || _announcedStateDeviceId != deviceId;
            // The first idle poll is not evidence that a CRM call ended.
            var suppressInitialIdle = observed.State == "idle"
                && _announcedActive is null
                && _announcedHeld is null
                && _announcedSetup is null;
            if (changed && !suppressInitialIdle)
            {
                events.Add(new PhoneEvent("call.state", new Dictionary<string, object?>
                {
                    ["deviceId"] = deviceId,
                    ["deviceName"] = deviceName,
                    ["active"] = active,
                    ["held"] = held,
                    ["setup"] = setup,
                    ["callId"] = observed.CallId ?? "",
                    ["number"] = observed.Number ?? ""
                }));
            }
        }

        return events;
    }

    public void Commit(PhoneEvent evt)
    {
        if (evt.Name == "call.incoming")
        {
            var ringing = evt.Data.TryGetValue("ringing", out var value) && value is bool flag && flag;
            _announcedRing = ringing;
            _announcedCallId = evt.Data.GetValueOrDefault("callId") as string;
            _announcedNumber = evt.Data.GetValueOrDefault("number") as string;
            _announcedRingDeviceId = evt.Data.GetValueOrDefault("deviceId") as string;
            return;
        }

        if (evt.Name != "call.state")
            return;
        _announcedActive = evt.Data.TryGetValue("active", out var active) && active is bool activeFlag && activeFlag;
        _announcedHeld = evt.Data.TryGetValue("held", out var held) && held is bool heldFlag && heldFlag;
        _announcedSetup = evt.Data.TryGetValue("setup", out var setup) && setup is int setupValue ? setupValue : 0;
        _announcedStateDeviceId = evt.Data.GetValueOrDefault("deviceId") as string;
    }

    private static PhoneEvent Incoming(string deviceId, string deviceName, string? number, bool ringing, string? callId)
        => new("call.incoming", new Dictionary<string, object?>
        {
            ["deviceId"] = deviceId,
            ["deviceName"] = deviceName,
            ["number"] = number ?? "",
            ["name"] = "",
            ["ringing"] = ringing,
            ["callId"] = callId ?? ""
        });
}

internal static class PhoneSyncSignals
{
    public static bool HasNewInbox(
        IReadOnlySet<(string Folder, string Handle)> known,
        IEnumerable<(string Folder, string Handle)> fresh)
        => fresh.Any(row => row.Folder == "Inbox" && row.Handle.Length > 0 && !known.Contains(row));
}
