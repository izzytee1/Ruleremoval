using PhoneEngine.Services;
using Xunit;

namespace PhoneEngine.Tests;

public class CallObservationTests
{
    [Theory]
    [InlineData("OK", "idle")]
    [InlineData("ERROR\r\nOK", "unknown")]
    [InlineData("NO CARRIER\r\nOK", "unknown")]
    [InlineData("RING\r\nOK", "unknown")]
    [InlineData("+CLIP: \"+12025550101\",145\r\nOK", "unknown")]
    [InlineData("+CLCC : malformed\r\nOK", "unknown")]
    [InlineData("+CLCC: 1,0,4,0,0\r\nOK", "unknown")]
    [InlineData("+CLCC: 1,1,2,0,0\r\nOK", "unknown")]
    [InlineData("+CLCC: 1,1,4,0,0\r\nOK", "ringing")]
    [InlineData("+CLCC: 1,0,0,0,0\r\nOK", "active")]
    [InlineData("+CLCC: 1,0,0,0,0\r\n+CLCC: 2,1,5,0,0\r\nOK", "multiple")]
    public void CallStatusRequiresUnambiguousNativeEvidence(string response, string expected)
        => Assert.Equal(expected, HfpDialerClient.ParseCallObservation(response).State);

    [Fact]
    public void AnswerRequiresAnObservedIncomingRingAndSameActiveCall()
    {
        var ring = HfpDialerClient.ParseCallObservation("+CLCC: 1,1,4,0,0,\"+12025550101\",145\r\nOK");
        var active = HfpDialerClient.ParseCallObservation("+CLCC: 1,1,0,0,0,\"+12025550101\",145\r\nOK");
        var other = HfpDialerClient.ParseCallObservation("+CLCC: 2,1,0,0,0,\"+12025550102\",145\r\nOK");
        Assert.True(EngineHost.IsObservedIncomingRing(ring));
        Assert.False(EngineHost.IsObservedIncomingRing(active));
        Assert.True(EngineHost.ConfirmAnswerTransition(ring, active));
        Assert.False(EngineHost.ConfirmAnswerTransition(ring, other));
        Assert.False(EngineHost.ConfirmAnswerTransition(ring, ring));
    }

    [Fact]
    public void IncomingControlRequiresTheNamedCallerAndNativeCall()
    {
        var ring = HfpDialerClient.ParseCallObservation("+CLCC: 1,1,4,0,0,\"+12025550101\",145\r\nOK");
        var hidden = HfpDialerClient.ParseCallObservation("+CLCC: 1,1,4,0,0\r\nOK");
        Assert.True(EngineHost.MatchesIncomingCaller(ring, "+1 (202) 555-0101", "1"));
        Assert.False(EngineHost.MatchesIncomingCaller(ring, "+12025550102", "1"));
        Assert.False(EngineHost.MatchesIncomingCaller(ring, "+12025550101", "2"));
        Assert.False(EngineHost.MatchesIncomingCaller(hidden, "+12025550101", "1"));
        Assert.True(EngineHost.MatchesIncomingCaller(ring, null, null));
        Assert.False(EngineHost.MatchesIncomingCaller(hidden, null, "2"));
    }

    [Fact]
    public void HangupCorrelationRejectsADifferentObservedCall()
    {
        var active = HfpDialerClient.ParseCallObservation("+CLCC: 4,1,0,0,0,\"+12025550101\",145\r\nOK");
        Assert.True(EngineHost.MatchesObservedCall(active, "(202) 555-0101", "4"));
        Assert.False(EngineHost.MatchesObservedCall(active, "+12025550101", "5"));
        Assert.False(EngineHost.MatchesObservedCall(active, "+12025550999", "4"));
        Assert.True(EngineHost.MatchesObservedCall(active, null, null));
        var held = HfpDialerClient.ParseCallObservation("+CLCC: 4,1,1,0,0,\"+12025550101\",145\r\nOK");
        Assert.True(EngineHost.MatchesObservedCall(held, "+12025550101", "4"));
        Assert.False(EngineHost.MatchesObservedCall(held, "+12025550101", "5"));
    }
}
