using PhoneEngine.Services;
using Xunit;

namespace PhoneEngine.Tests;

public class HoldStateTests
{
    [Theory]
    [InlineData("active", "held", true)]
    [InlineData("held", "active", false)]
    public void ObservedTransitionConfirmsActualHoldState(string before, string after, bool held)
    {
        Assert.Equal(held, EngineHost.ConfirmHoldTransition(
            (before, "12025550101", "1", true),
            (after, "+1 (202) 555-0101", "1", true)));
    }

    [Theory]
    [InlineData("active", "1", "+12025550101", true)]
    [InlineData("idle", null, null, false)]
    [InlineData("unknown", null, null, false)]
    [InlineData("multiple", null, null, false)]
    [InlineData("held", "2", "+12025550101", true)]
    [InlineData("held", "1", "+12025550102", true)]
    [InlineData("held", "1", null, true)]
    [InlineData("held", "1", "+12025550101", false)]
    public void NoConfirmationForUnchangedUnknownOrDifferentCall(string state, string? id, string? number, bool outgoing)
    {
        Assert.Null(EngineHost.ConfirmHoldTransition(
            ("active", "+12025550101", "1", true), (state, number, id, outgoing)));
    }
}
