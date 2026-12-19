using PhoneEngine.Models;
using PhoneEngine.Services;
using Xunit;

namespace PhoneEngine.Tests;

public class DeviceSelectionTests
{
    private static DeviceRecord Phone(string id) =>
        new(id, "iPhone " + id, true, false, "Connected", true, null, null,
            new Dictionary<string, object?>());

    [Theory]
    [InlineData("device:")]
    [InlineData("device:all")]
    [InlineData("device:selected")]
    [InlineData("device:roundrobin")]
    [InlineData("device:round-robin")]
    [InlineData("device:disconnected")]
    [InlineData("disconnected")]
    public void MissingExactDeviceDoesNotFallBackToAnotherHandset(string selector)
    {
        var phones = new[] { Phone("a"), Phone("b") };
        Assert.Null(EngineHost.ResolveConnectedDevice(phones, selector, "a", 0));
    }

    [Fact]
    public void ExactSelectorCanSwitchAndRoutingModesRetainTheirMeaning()
    {
        var phones = new[] { Phone("a"), Phone("b") };
        Assert.Same(phones[1], EngineHost.ResolveConnectedDevice(phones, "device:b", "a", 0));
        Assert.Same(phones[1], EngineHost.ResolveConnectedDevice(phones, "selected", "b", 0));
        Assert.Same(phones[1], EngineHost.ResolveConnectedDevice(phones, "round-robin", "a", 1));
        Assert.Same(phones[0], EngineHost.ResolveConnectedDevice(phones, "roundrobin", "b", 2));
        Assert.Null(EngineHost.ResolveConnectedDevice(Array.Empty<DeviceRecord>(), "device:b", "b", 0));
    }

    [Theory]
    [InlineData("all")]
    [InlineData("selected")]
    [InlineData("roundrobin")]
    public void PrefixedModeNameIsALiteralDeviceId(string id)
    {
        var phones = new[] { Phone("a"), Phone(id) };
        Assert.Same(phones[1], EngineHost.ResolveConnectedDevice(phones, "device:" + id, "a", 0));
    }
}
