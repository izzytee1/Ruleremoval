using System.Text;
using PhoneEngine.Services;
using Xunit;

namespace PhoneEngine.Tests;

/// <summary>
/// Byte-level tests for the OBEX/MAP packets the engine puts on the RFCOMM
/// socket. These verify real protocol construction and decoding; they do not
/// require Bluetooth.
/// </summary>
public class ObexPacketBuilderTests
{
    private static ushort BigEndian(byte high, byte low) => (ushort)((high << 8) | low);

    [Fact]
    public void ConnectHasTheFixedObexHeaderAndAccurateLength()
    {
        var packet = ObexMapPacketBuilder.Connect(BluetoothServiceIds.ObexMapMasTarget);

        Assert.Equal(0x80, packet[0]);                       // CONNECT
        Assert.Equal(packet.Length, BigEndian(packet[1], packet[2]));
        Assert.Equal(0x10, packet[3]);                       // OBEX 1.0
        Assert.Equal(0x00, packet[4]);                       // flags
        Assert.Equal(0xFFFF, BigEndian(packet[5], packet[6]));
    }

    [Theory]
    [InlineData((ushort)1024)]
    [InlineData((ushort)8192)]
    [InlineData((ushort)0xFFFF)]
    public void ConnectNegotiatesTheRequestedMaximumPacketSize(ushort maxPacket)
    {
        var packet = ObexMapPacketBuilder.Connect(BluetoothServiceIds.ObexMapMasTarget, maxPacket);
        Assert.Equal(maxPacket, BigEndian(packet[5], packet[6]));
    }

    [Fact]
    public void ConnectCarriesTheMapTargetUuidInNetworkOrder()
    {
        var packet = ObexMapPacketBuilder.Connect(BluetoothServiceIds.ObexMapMasTarget);
        var targetIndex = Array.IndexOf(packet, ObexMapPacketBuilder.HeaderTarget, 7);

        Assert.True(targetIndex > 0, "Target header must be present.");
        Assert.Equal(19, BigEndian(packet[targetIndex + 1], packet[targetIndex + 2])); // 16 bytes + 3
        var uuid = packet.Skip(targetIndex + 3).Take(16).ToArray();
        Assert.Equal("BB582B40420C11DBB0DE0800200C9A66", Convert.ToHexString(uuid));
    }

    [Fact]
    public void ConnectAppendsMapSupportedFeaturesOnlyWhenAsked()
    {
        var plain = ObexMapPacketBuilder.Connect(BluetoothServiceIds.ObexMapMasTarget);
        var withFeatures = ObexMapPacketBuilder.Connect(
            BluetoothServiceIds.ObexMapMasTarget, 8192, ObexMapPacketBuilder.MapSupportedFeatures(0x24));

        Assert.DoesNotContain(ObexMapPacketBuilder.HeaderApplicationParameters, plain.Skip(7));
        Assert.Contains(ObexMapPacketBuilder.HeaderApplicationParameters, withFeatures.Skip(7));
        Assert.Equal(withFeatures.Length, BigEndian(withFeatures[1], withFeatures[2]));
    }

    [Fact]
    public void MapSupportedFeaturesEncodesTagAndBigEndianValue()
    {
        var parameters = ObexMapPacketBuilder.MapSupportedFeatures(0x00000024);
        Assert.Equal(new byte[] { 0x29, 0x04, 0x00, 0x00, 0x00, 0x24 }, parameters);
    }

    [Fact]
    public void GetCarriesConnectionIdTypeAndOptionalName()
    {
        var packet = ObexMapPacketBuilder.Get(0xDEADBEEF, "x-bt/message", "handle-1");

        Assert.Equal(0x83, packet[0]);                       // GET final
        Assert.Equal(packet.Length, BigEndian(packet[1], packet[2]));
        Assert.Equal(ObexMapPacketBuilder.HeaderConnectionId, packet[3]);
        Assert.Equal(0xDEADBEEF, (uint)((packet[4] << 24) | (packet[5] << 16) | (packet[6] << 8) | packet[7]));

        var decoded = ObexPacketParser.Decode(packet);
        Assert.Contains("Name=handle-1", decoded.Headers);
        Assert.Contains("Type=x-bt/message", decoded.Headers);
    }

    [Fact]
    public void GetOmitsTheNameHeaderWhenNoNameIsSupplied()
    {
        var decoded = ObexPacketParser.Decode(ObexMapPacketBuilder.Get(1, "x-bt/MAP-msg-listing"));
        Assert.DoesNotContain(decoded.Headers, header => header.StartsWith("Name=", StringComparison.Ordinal));
    }

    [Fact]
    public void TypeHeadersAreNullTerminatedAscii()
    {
        var packet = ObexMapPacketBuilder.Get(1, "x-bt/phonebook");
        var typeIndex = Array.IndexOf(packet, ObexMapPacketBuilder.HeaderType);
        var length = BigEndian(packet[typeIndex + 1], packet[typeIndex + 2]);
        var value = packet.Skip(typeIndex + 3).Take(length - 3).ToArray();
        Assert.Equal("x-bt/phonebook\0", Encoding.ASCII.GetString(value));
    }

    [Fact]
    public void NameHeadersAreNullTerminatedBigEndianUnicode()
    {
        var packet = ObexMapPacketBuilder.SetPath(1, "telecom");
        // SetPath is opcode(1) + length(2) + flags(2) + ConnectionId header(1+4),
        // so the Name header always starts at byte 10.
        const int nameIndex = 10;
        Assert.Equal(ObexMapPacketBuilder.HeaderName, packet[nameIndex]);
        var length = BigEndian(packet[nameIndex + 1], packet[nameIndex + 2]);
        var value = packet.Skip(nameIndex + 3).Take(length - 3).ToArray();
        Assert.Equal("telecom\0", Encoding.BigEndianUnicode.GetString(value));
    }

    [Fact]
    public void PutPlacesTheBodyInAnEndOfBodyHeader()
    {
        var body = Encoding.UTF8.GetBytes("BEGIN:BMSG\r\nEND:BMSG\r\n");
        var packet = ObexMapPacketBuilder.Put(7, "x-bt/message", null, body);

        Assert.Equal(0x82, packet[0]);                       // PUT final
        Assert.Equal(packet.Length, BigEndian(packet[1], packet[2]));
        var decoded = ObexPacketParser.Decode(packet);
        Assert.Equal("BEGIN:BMSG\r\nEND:BMSG\r\n", decoded.BodyText);
    }

    [Fact]
    public void SetPathUsesBackupFlagsCorrectly()
    {
        Assert.Equal(0x02, ObexMapPacketBuilder.SetPath(1, "telecom")[3]);
        Assert.Equal(0x03, ObexMapPacketBuilder.SetPath(1, "telecom", backup: true)[3]);
        // A root SetPath still carries an (empty) Name header, which is how the
        // MAP server is told to return to the root folder.
        Assert.Contains(ObexMapPacketBuilder.HeaderName, ObexMapPacketBuilder.SetPath(1, string.Empty));
    }

    [Fact]
    public void ContinueGetIsAConnectionIdOnlyRequest()
    {
        var packet = ObexMapPacketBuilder.ContinueGet(0x01020304);
        Assert.Equal(8, packet.Length);
        Assert.Equal(0x83, packet[0]);
        Assert.Equal(packet.Length, BigEndian(packet[1], packet[2]));
    }

    [Fact]
    public void AppParamsEncodesEachTagLengthValueTriplet()
    {
        var parameters = ObexMapPacketBuilder.AppParams(
            (0x01, ObexMapPacketBuilder.UInt16Value(250)),
            (0x02, ObexMapPacketBuilder.UInt16Value(0)),
            (0x13, new byte[] { 0xFF }));

        Assert.Equal(new byte[] { 0x01, 0x02, 0x00, 0xFA, 0x02, 0x02, 0x00, 0x00, 0x13, 0x01, 0xFF }, parameters);
    }

    [Fact]
    public void AppParamsRejectsAValueTooLongForItsLengthByte()
    {
        Assert.Throws<OverflowException>(() => ObexMapPacketBuilder.AppParams((0x01, new byte[256])));
    }

    [Fact]
    public void UInt16ValuesAreBigEndian()
    {
        Assert.Equal(new byte[] { 0x00, 0xFA }, ObexMapPacketBuilder.UInt16Value(250));
        Assert.Equal(new byte[] { 0xFF, 0xFF }, ObexMapPacketBuilder.UInt16Value(ushort.MaxValue));
    }
}

public class ObexPacketParserTests
{
    [Fact]
    public void AnEmptyPacketDecodesToAnEmptyResult()
    {
        var decoded = ObexPacketParser.Decode(Array.Empty<byte>());
        Assert.Equal("Empty", decoded.CodeName);
        Assert.Equal(0, decoded.Opcode);
        Assert.Empty(decoded.Headers);
        Assert.Equal(string.Empty, decoded.BodyText);
    }

    [Theory]
    [InlineData((byte)0xA0, "Success")]
    [InlineData((byte)0x90, "Continue")]
    [InlineData((byte)0xC0, "Bad Request")]
    [InlineData((byte)0xC1, "Unauthorized")]
    [InlineData((byte)0xC3, "Forbidden")]
    [InlineData((byte)0xC4, "Not Found")]
    [InlineData((byte)0xC5, "Method Not Allowed")]
    [InlineData((byte)0xC6, "Not Acceptable")]
    [InlineData((byte)0xD0, "Internal Server Error")]
    [InlineData((byte)0xD3, "Service Unavailable")]
    public void EveryMappedResponseCodeIsNamed(byte code, string expected)
    {
        Assert.Equal(expected, ObexPacketParser.Decode(new byte[] { code, 0x00, 0x03 }).CodeName);
    }

    [Fact]
    public void AnUnmappedResponseCodeFallsBackToHex()
    {
        Assert.Equal("0xCA", ObexPacketParser.Decode(new byte[] { 0xCA, 0x00, 0x03 }).CodeName);
    }

    [Fact]
    public void ConnectResponsesYieldMaxPacketSizeAndConnectionId()
    {
        var packet = new byte[] { 0xA0, 0x00, 0x10, 0x10, 0x00, 0x20, 0x00, 0xCB, 0x00, 0x00, 0x00, 0x05, 0x4A, 0x00, 0x03, 0x00 };
        var decoded = ObexPacketParser.Decode(packet, isConnectResponse: true);

        Assert.Equal("Success", decoded.CodeName);
        Assert.Equal((ushort?)0x2000, decoded.MaxPacketSize);
        Assert.Equal(5u, decoded.ConnectionId);
    }

    [Fact]
    public void AuthenticateChallengeIsReported()
    {
        var packet = new byte[] { 0xC1, 0x00, 0x08, 0x4D, 0x00, 0x05, 0x01, 0x02 };
        Assert.True(ObexPacketParser.Decode(packet).AuthenticationRequested);
        Assert.False(ObexPacketParser.Decode(new byte[] { 0xA0, 0x00, 0x03 }).AuthenticationRequested);
    }

    [Fact]
    public void BodyAndEndOfBodyHeadersAreConcatenatedIntoBodyText()
    {
        var first = Encoding.UTF8.GetBytes("Hello ");
        var second = Encoding.UTF8.GetBytes("world");
        var packet = new List<byte> { 0xA0, 0x00, 0x00 };
        packet.Add(ObexMapPacketBuilder.HeaderBody);
        packet.Add((byte)((first.Length + 3) >> 8));
        packet.Add((byte)(first.Length + 3));
        packet.AddRange(first);
        packet.Add(ObexMapPacketBuilder.HeaderEndOfBody);
        packet.Add((byte)((second.Length + 3) >> 8));
        packet.Add((byte)(second.Length + 3));
        packet.AddRange(second);
        var bytes = packet.ToArray();
        bytes[1] = (byte)(bytes.Length >> 8);
        bytes[2] = (byte)bytes.Length;

        Assert.Equal("Hello world", ObexPacketParser.Decode(bytes).BodyText);
    }

    [Fact]
    public void TruncatedHeadersAreReportedInsteadOfThrowing()
    {
        Assert.Contains("truncated length", string.Join(";", ObexPacketParser.Decode(new byte[] { 0xA0, 0x00, 0x05, 0x48, 0x00 }).Headers));
        Assert.Contains("truncated byte value", string.Join(";", ObexPacketParser.Decode(new byte[] { 0xA0, 0x00, 0x04, 0x93 }).Headers));
        Assert.Contains("truncated uint32 value", string.Join(";", ObexPacketParser.Decode(new byte[] { 0xA0, 0x00, 0x05, 0xCB, 0x01 }).Headers));
    }

    [Fact]
    public void AHeaderLengthLongerThanThePacketIsRejected()
    {
        var headers = ObexPacketParser.Decode(new byte[] { 0xA0, 0x00, 0x06, 0x48, 0xFF, 0xFF }).Headers;
        Assert.Contains("invalid length", string.Join(";", headers));
    }

    [Fact]
    public void MessageListingEntriesAreParsedFromMapXml()
    {
        const string xml = """
        <MAP-msg-listing version="1.0">
          <msg handle="20000100001" subject="Hi" datetime="20260914T101500" sender_addressing="+12125550100"
               recipient_addressing="+12125550111" type="SMS_GSM" read="no" sent="no" size="12"/>
          <msg handle="20000100002" datetime="20260914T101600" type="SMS_GSM" sent="yes"/>
        </MAP-msg-listing>
        """;

        var entries = ObexPacketParser.ExtractMessageListingEntries(xml);

        Assert.Equal(2, entries.Count);
        Assert.Equal("20000100001", entries[0].Handle);
        Assert.Equal("20260914T101500", entries[0].DateTime);
        Assert.Equal("+12125550100", entries[0].SenderAddressing);
        Assert.Equal("+12125550111", entries[0].RecipientAddressing);
        Assert.Equal("SMS_GSM", entries[0].Type);
        Assert.False(entries[0].Sent);
        Assert.True(entries[1].Sent);
    }

    [Fact]
    public void DuplicateHandlesInAListingAreCollapsed()
    {
        const string xml = """
        <MAP-msg-listing version="1.0">
          <msg handle="A" datetime="1"/><msg handle="A" datetime="2"/><msg handle="B" datetime="3"/>
        </MAP-msg-listing>
        """;
        var entries = ObexPacketParser.ExtractMessageListingEntries(xml);
        Assert.Equal(new[] { "A", "B" }, entries.Select(entry => entry.Handle).ToArray());
        Assert.Equal("1", entries[0].DateTime);
    }

    [Fact]
    public void AnUnparseableXmlFragmentFallsBackToHandleScraping()
    {
        // Some phones return a fragment with no root element and no closing tag.
        const string fragment = "<msg handle=\"AAA1\" type=\"SMS_GSM\"/><msg handle=\"AAA2\"";
        var entries = ObexPacketParser.ExtractMessageListingEntries(fragment);

        Assert.Equal(new[] { "AAA1", "AAA2" }, entries.Select(entry => entry.Handle).ToArray());
        Assert.All(entries, entry => Assert.Equal(string.Empty, entry.DateTime));
    }

    [Fact]
    public void AnEmptyOrHandleFreeListingYieldsNothing()
    {
        Assert.Empty(ObexPacketParser.ExtractMessageListingEntries(""));
        Assert.Empty(ObexPacketParser.ExtractMessageListingEntries("   "));
        Assert.Empty(ObexPacketParser.ExtractMessageListingEntries("<MAP-msg-listing version=\"1.0\"/>"));
        Assert.Empty(ObexPacketParser.ExtractMessageListingEntries("<MAP-msg-listing><msg handle=\"\"/></MAP-msg-listing>"));
    }

    [Fact]
    public void SummaryReportsCodeLengthAndBody()
    {
        var summary = ObexPacketParser.ToSummary(ObexPacketParser.Decode(
            ObexMapPacketBuilder.Put(9, "x-bt/message", null, Encoding.UTF8.GetBytes("body text"))));

        Assert.Contains("Length=", summary);
        Assert.Contains("ConnectionId=0x00000009", summary);
        Assert.Contains("Body=body text", summary);
    }

    [Fact]
    public void SummaryTruncatesAVeryLargeBody()
    {
        var big = Encoding.UTF8.GetBytes(new string('x', 2000));
        var summary = ObexPacketParser.ToSummary(ObexPacketParser.Decode(ObexMapPacketBuilder.Put(1, "x-bt/message", null, big)));
        Assert.Contains("...", summary);
        Assert.True(summary.Length < 1200);
    }
}

public class ObexConnectValidatorTests
{
    [Fact]
    public void EveryShippedConnectProfileValidates()
    {
        var profiles = MapConnectProfileFactory.CreateProfiles();
        Assert.Equal(5, profiles.Count);
        Assert.All(profiles, profile => Assert.True(profile.Validation.IsValid, profile.Validation.Summary));
        Assert.Equal(new[] { 1, 2, 3, 4, 5 }, profiles.Select(p => p.AttemptNumber).ToArray());
        Assert.Equal(2, profiles.Count(p => p.IncludeMapSupportedFeatures));
    }

    [Fact]
    public void AShortPacketIsRejected()
    {
        var result = ObexConnectValidator.ValidateMapConnect(new byte[] { 0x80, 0x00 }, BluetoothServiceIds.ObexMapMasTarget);
        Assert.False(result.IsValid);
        Assert.Contains(result.Errors, error => error.Contains("7-byte", StringComparison.Ordinal));
    }

    [Fact]
    public void AWrongOpcodeVersionOrFlagIsRejected()
    {
        var packet = ObexMapPacketBuilder.Connect(BluetoothServiceIds.ObexMapMasTarget);

        var wrongOpcode = (byte[])packet.Clone();
        wrongOpcode[0] = 0x83;
        Assert.False(ObexConnectValidator.ValidateMapConnect(wrongOpcode, BluetoothServiceIds.ObexMapMasTarget).IsValid);

        var wrongVersion = (byte[])packet.Clone();
        wrongVersion[3] = 0x11;
        Assert.False(ObexConnectValidator.ValidateMapConnect(wrongVersion, BluetoothServiceIds.ObexMapMasTarget).IsValid);

        var wrongFlags = (byte[])packet.Clone();
        wrongFlags[4] = 0x01;
        Assert.False(ObexConnectValidator.ValidateMapConnect(wrongFlags, BluetoothServiceIds.ObexMapMasTarget).IsValid);
    }

    [Fact]
    public void ADeclaredLengthThatDisagreesWithTheBufferIsRejected()
    {
        var packet = ObexMapPacketBuilder.Connect(BluetoothServiceIds.ObexMapMasTarget);
        packet[2] = (byte)(packet[2] + 1);
        var result = ObexConnectValidator.ValidateMapConnect(packet, BluetoothServiceIds.ObexMapMasTarget);
        Assert.False(result.IsValid);
        Assert.Contains(result.Errors, error => error.Contains("length field", StringComparison.Ordinal));
    }

    [Fact]
    public void AConnectForTheWrongTargetIsRejected()
    {
        var packet = ObexMapPacketBuilder.Connect(BluetoothServiceIds.ObexPbapPseTarget);
        Assert.False(ObexConnectValidator.ValidateMapConnect(packet, BluetoothServiceIds.ObexMapMasTarget).IsValid);
    }

    [Fact]
    public void DescribeConnectRequestSummarizesTheFixedFields()
    {
        var description = ObexConnectValidator.DescribeConnectRequest(
            ObexMapPacketBuilder.Connect(BluetoothServiceIds.ObexMapMasTarget), BluetoothServiceIds.ObexMapMasTarget);

        Assert.Contains("validation passed", description);
        Assert.Contains("Opcode=0x80", description);
        Assert.Contains("MaximumPacketSize=65535", description);
    }
}

public class ServiceIdAndUtilityTests
{
    [Theory]
    [InlineData((ushort)0x1132, "00001132-0000-1000-8000-00805f9b34fb")]
    [InlineData((ushort)0x112F, "0000112f-0000-1000-8000-00805f9b34fb")]
    [InlineData((ushort)0x111E, "0000111e-0000-1000-8000-00805f9b34fb")]
    public void ShortFormServiceIdsExpandToTheBluetoothBaseUuid(ushort shortId, string expected)
    {
        Assert.Equal(expected, BluetoothServiceIds.FromShortId(shortId).ToString());
    }

    [Fact]
    public void TheDeclaredProfileIdsAreTheOnesTheEngineConnectsTo()
    {
        Assert.Equal(BluetoothServiceIds.FromShortId(0x1132), BluetoothServiceIds.MapMessageAccessServer);
        Assert.Equal(BluetoothServiceIds.FromShortId(0x112F), BluetoothServiceIds.PbapPhoneBookServer);
        Assert.Equal(BluetoothServiceIds.FromShortId(0x111E), BluetoothServiceIds.HandsFree);
        Assert.Equal(BluetoothServiceIds.FromShortId(0x111F), BluetoothServiceIds.HandsFreeAudioGateway);
        Assert.Equal(BluetoothServiceIds.FromShortId(0x1112), BluetoothServiceIds.HeadsetAudioGateway);
    }

    [Fact]
    public void HexRenderingIsSpaceSeparatedUppercaseWithAnEmptyMarker()
    {
        Assert.Equal("<empty>", HexUtil.ToHex(Array.Empty<byte>()));
        Assert.Equal("00 0F A0 FF", HexUtil.ToHex(new byte[] { 0x00, 0x0F, 0xA0, 0xFF }));
    }

    [Theory]
    [InlineData("+12125550100", "•••••••0100")]
    [InlineData("2125550100", "••••••0100")]
    [InlineData("(212) 555-0100", "••••••0100")]
    [InlineData("0100", "0100")]
    [InlineData("", "")]
    public void PhoneMaskingKeepsOnlyTheLastFourDigits(string input, string expected)
    {
        Assert.Equal(expected, CoreProtocolUtil.MaskPhone(input));
    }

    [Fact]
    public async Task WithTimeoutReturnsTheResultOfATaskThatFinishesInTime()
    {
        var result = await CoreProtocolUtil.WithTimeout(Task.FromResult(42), TimeSpan.FromSeconds(5), CancellationToken.None);
        Assert.Equal(42, result);
    }

    [Fact]
    public async Task WithTimeoutThrowsWhenTheTaskOverruns()
    {
        await Assert.ThrowsAsync<TimeoutException>(() => CoreProtocolUtil.WithTimeout(
            Task.Delay(TimeSpan.FromSeconds(30)), TimeSpan.FromMilliseconds(50), CancellationToken.None));
    }

    [Fact]
    public async Task WithTimeoutPropagatesCancellationRatherThanReportingATimeout()
    {
        using var cts = new CancellationTokenSource();
        cts.Cancel();
        await Assert.ThrowsAsync<OperationCanceledException>(() => CoreProtocolUtil.WithTimeout(
            Task.Delay(TimeSpan.FromSeconds(30), CancellationToken.None), TimeSpan.FromMilliseconds(20), cts.Token));
    }

    [Fact]
    public void GuidToNetworkBytesPreservesTextualOrder()
    {
        var bytes = CoreProtocolUtil.GuidToNetworkBytes(Guid.Parse("BB582B40-420C-11DB-B0DE-0800200C9A66"));
        Assert.Equal("BB582B40420C11DBB0DE0800200C9A66", Convert.ToHexString(bytes));
    }
}

public class DiagnosticLoggerTests
{
    [Fact]
    public void EveryLevelIsRecordedWithItsSource()
    {
        var log = new DiagnosticLogger();
        log.Info("MAP", "info");
        log.Warn("HFP", "warn");
        log.Error("PBAP", "error");
        log.Debug("BRIDGE", "debug");

        var entries = log.Entries;
        Assert.Equal(new[] { "INFO", "WARN", "ERROR", "DEBUG" }, entries.Select(entry => entry.Level).ToArray());
        Assert.Equal(new[] { "MAP", "HFP", "PBAP", "BRIDGE" }, entries.Select(entry => entry.Source).ToArray());
        Assert.Contains("MAP: info", entries[0].ToString());
    }

    [Fact]
    public void RetentionIsBoundedAndKeepsTheNewestEntries()
    {
        var log = new DiagnosticLogger();
        for (var index = 0; index < 6000; index++) log.Info("MAP", $"entry-{index}");

        var entries = log.Entries;
        Assert.Equal(5000, entries.Count);
        Assert.Equal("entry-1000", entries[0].Message);
        Assert.Equal("entry-5999", entries[^1].Message);
    }

    [Fact]
    public void ConcurrentWritersDoNotLoseOrCorruptEntries()
    {
        var log = new DiagnosticLogger();
        Parallel.For(0, 8, worker =>
        {
            for (var index = 0; index < 200; index++) log.Info("MAP", $"{worker}-{index}");
        });
        Assert.Equal(1600, log.Entries.Count);
    }
}
