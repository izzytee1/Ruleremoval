using System.Text.Json;
using PhoneEngine.Services;
using Xunit;

namespace PhoneEngine.Tests;

public sealed class PhoneLinkPlannerTests
{
    private static readonly DateTimeOffset Now = DateTimeOffset.Parse("2026-12-19T00:00:00Z");

    [Fact]
    public void IdlePreferredPhoneIsConnectedAndObserved()
    {
        var planner = new PhoneLinkPlanner();
        var decision = planner.Decide(Now, "phone-a", null, linkUp: false, commandBusy: false, inventoryReliable: true);
        Assert.Equal(PhoneLinkAction.Connect, decision.Action);
        Assert.Equal("phone-a", decision.DeviceId);

        planner.NoteConnected();
        decision = planner.Decide(Now, "phone-a", "phone-a", linkUp: true, commandBusy: false, inventoryReliable: true);
        Assert.Equal(PhoneLinkAction.Observe, decision.Action);
        Assert.Equal("phone-a", decision.DeviceId);
    }

    [Fact]
    public void UserCommandAndBackoffBlockANewConnection()
    {
        var planner = new PhoneLinkPlanner();
        Assert.Equal(PhoneLinkAction.None, planner.Decide(Now, "phone-a", null, false, commandBusy: true, inventoryReliable: true).Action);

        planner.NoteLinkFault(Now);
        Assert.Equal(PhoneLinkAction.None, planner.Decide(Now.AddSeconds(1), "phone-a", null, false, false, true).Action);
        Assert.Equal(PhoneLinkAction.Connect, planner.Decide(Now.AddSeconds(2), "phone-a", null, false, false, true).Action);
    }

    [Fact]
    public void LiveCallStaysOnItsHandsetUntilItIsIdle()
    {
        var planner = new PhoneLinkPlanner();
        planner.NoteObservation(new PhoneObservation("active", "+12025550101", "1", true));
        var decision = planner.Decide(Now, "phone-b", "phone-a", linkUp: true, commandBusy: false, inventoryReliable: true);
        Assert.Equal(PhoneLinkAction.Observe, decision.Action);
        Assert.Equal("phone-a", decision.DeviceId);

        planner.NoteObservation(new PhoneObservation("idle", null, null, false));
        decision = planner.Decide(Now, "phone-b", "phone-a", linkUp: true, commandBusy: false, inventoryReliable: true);
        Assert.Equal(PhoneLinkAction.Connect, decision.Action);
        Assert.Equal("phone-b", decision.DeviceId);
    }

    [Fact]
    public void MissingPreferredPhoneReleasesOnlyAReliableIdleLink()
    {
        var planner = new PhoneLinkPlanner();
        Assert.Equal(PhoneLinkAction.None, planner.Decide(Now, null, "phone-a", true, false, inventoryReliable: false).Action);

        planner.NoteObservation(new PhoneObservation("active", "+12025550101", "1", false));
        Assert.Equal(PhoneLinkAction.Observe, planner.Decide(Now, null, "phone-a", true, false, inventoryReliable: true).Action);

        planner.NoteObservation(new PhoneObservation("idle", null, null, false));
        Assert.Equal(PhoneLinkAction.Release, planner.Decide(Now, null, "phone-a", true, false, inventoryReliable: true).Action);
    }

    [Fact]
    public void IncomingRingIsAnnouncedOnceAndNotClearedByAnUnknownPoll()
    {
        var planner = new PhoneLinkPlanner();
        var ring = new PhoneObservation("ringing", "+12025550101", "4", false);
        var first = planner.PlanNotifications("phone-a", "iPhone", ring);
        Assert.Contains(first, evt => evt.Name == "call.incoming" && evt.Data["ringing"] is true && evt.Data["callId"] as string == "4");
        Assert.Contains(first, evt => evt.Name == "call.state" && evt.Data["callId"] as string == "4" && evt.Data["number"] as string == "+12025550101");
        foreach (var evt in first)
            planner.Commit(evt);

        var repeat = planner.PlanNotifications("phone-a", "iPhone", ring);
        Assert.DoesNotContain(repeat, evt => evt.Name == "call.incoming");
        Assert.Empty(planner.PlanNotifications("phone-a", "iPhone", new PhoneObservation("unknown", null, null, false)));

        var ended = planner.PlanNotifications("phone-a", "iPhone", new PhoneObservation("idle", null, null, false));
        var incoming = Assert.Single(ended, evt => evt.Name == "call.incoming");
        Assert.False(Assert.IsType<bool>(incoming.Data["ringing"]));
        Assert.Equal("+12025550101", incoming.Data["number"]);
    }

    [Fact]
    public void OutgoingAndInitialIdleAreNotReportedAsIncomingCalls()
    {
        var planner = new PhoneLinkPlanner();
        Assert.Empty(planner.PlanNotifications("phone-a", "iPhone", new PhoneObservation("idle", null, null, false)));

        var outgoing = planner.PlanNotifications("phone-a", "iPhone", new PhoneObservation("outgoing_ringing", "+12025550101", "1", true));
        Assert.DoesNotContain(outgoing, evt => evt.Name == "call.incoming");
        var state = Assert.Single(outgoing, evt => evt.Name == "call.state");
        Assert.Equal(1, state.Data["setup"]);
        Assert.False(Assert.IsType<bool>(state.Data["active"]));
    }

    [Fact]
    public void ActiveStateIsNotRepeatedUntilItChanges()
    {
        var planner = new PhoneLinkPlanner();
        var active = new PhoneObservation("active", "+12025550101", "1", true);
        var first = planner.PlanNotifications("phone-a", "iPhone", active);
        Assert.Single(first, evt => evt.Name == "call.state");
        foreach (var evt in first)
            planner.Commit(evt);
        Assert.Empty(planner.PlanNotifications("phone-a", "iPhone", active));
    }

    [Fact]
    public void RelayEventFrameIsNotACommandReply()
    {
        var frame = RelayClient.BuildEventFrame("call.incoming", new Dictionary<string, object?>
        {
            ["deviceId"] = "phone-a",
            ["ringing"] = true,
            ["number"] = "+12025550101"
        });
        using var document = JsonDocument.Parse(frame);
        Assert.False(document.RootElement.TryGetProperty("id", out _));
        Assert.Equal("call.incoming", document.RootElement.GetProperty("event").GetString());
        Assert.True(document.RootElement.GetProperty("data").GetProperty("ringing").GetBoolean());
        Assert.Throws<ArgumentOutOfRangeException>(() => RelayClient.BuildEventFrame("command", new Dictionary<string, object?>()));
    }

    [Fact]
    public void DisconnectedRelayAcceptsABoundedEventQueueWithoutBlocking()
    {
        using var relay = new RelayClient(
            new DiagnosticLogger(),
            new BridgeCommandRouter(),
            "wss://crm.example/api/v1/phone/relay",
            new CrmRelaySession("token", "org"));
        var data = new Dictionary<string, object?> { ["deviceId"] = "phone-a" };
        var accepted = 0;
        for (var i = 0; i < RelayClient.EventQueueCapacity + 4; i++)
        {
            if (relay.TryPublishEvent("sms.synced", data))
                accepted++;
        }

        Assert.Equal(RelayClient.EventQueueCapacity, accepted);
        relay.Dispose();
        Assert.False(relay.TryPublishEvent("sms.synced", data));
    }

    [Fact]
    public void OnlyANewInboxHandleRequestsMessageSync()
    {
        var known = new HashSet<(string Folder, string Handle)> { ("Inbox", "old"), ("Sent", "map-1") };
        Assert.False(PhoneSyncSignals.HasNewInbox(known, new[] { ("Inbox", "old"), ("Sent", "map-2") }));
        Assert.True(PhoneSyncSignals.HasNewInbox(known, new[] { ("Inbox", "new") }));
        Assert.False(PhoneSyncSignals.HasNewInbox(known, new[] { ("Inbox", "") }));
    }
}
