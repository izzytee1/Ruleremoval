using System.Text;
using PhoneEngine.Models;
using PhoneEngine.Services;
using Xunit;

namespace PhoneEngine.Tests;

/// <summary>
/// MAP SMS send (bMessage construction), MAP SMS receive (bMessage parsing),
/// and the SQLite message history. Real logic, real SQLite; no Bluetooth.
/// </summary>
public class BMessageBuilderTests
{
    [Fact]
    public void AnSmsIsWrappedInACompleteBMessageEnvelope()
    {
        var bMessage = BMessageBuilder.BuildSms("+12125550100", "Hello there");

        Assert.StartsWith("BEGIN:BMSG\r\n", bMessage);
        Assert.EndsWith("END:BMSG\r\n", bMessage);
        foreach (var marker in new[] { "VERSION:1.0", "STATUS:UNREAD", "TYPE:SMS_GSM", "FOLDER:telecom/msg/outbox",
                                       "BEGIN:BENV", "END:BENV", "BEGIN:BBODY", "END:BBODY", "BEGIN:MSG", "END:MSG" })
        {
            Assert.Contains(marker, bMessage);
        }
        Assert.Contains("TEL:+12125550100", bMessage);
        Assert.Contains("Hello there", bMessage);
    }

    [Fact]
    public void TheDeclaredLengthIsTheUtf8ByteCountOfTheBodyOnly()
    {
        var body = "Café — naïve";           // multi-byte characters
        var bMessage = BMessageBuilder.BuildSms("+12125550100", body);
        var expected = Encoding.UTF8.GetByteCount(body);

        Assert.Contains($"LENGTH:{expected}", bMessage);
        Assert.Contains("CHARSET:UTF-8", bMessage);
        Assert.True(expected > body.Length, "The sample must actually contain multi-byte characters.");
    }

    [Fact]
    public void WindowsLineEndingsInTheBodyAreNormalizedAndTrimmed()
    {
        var bMessage = BMessageBuilder.BuildSms("+12125550100", "  line one\r\nline two  ");
        var start = bMessage.IndexOf("BEGIN:MSG\r\n", StringComparison.Ordinal) + "BEGIN:MSG\r\n".Length;
        var end = bMessage.IndexOf("\r\nEND:MSG", StringComparison.Ordinal);

        Assert.Equal("line one\nline two", bMessage[start..end]);
    }

    [Fact]
    public void TheRecipientAppearsInBothTheOriginatorAndEnvelopeVCards()
    {
        var bMessage = BMessageBuilder.BuildSms(" +12125550100 ", "hi");
        Assert.Equal(2, bMessage.Split("TEL:+12125550100").Length - 1);
        Assert.Equal(2, bMessage.Split("BEGIN:VCARD").Length - 1);
    }

    [Fact]
    public void ABuiltSmsRoundTripsThroughTheParser()
    {
        var parsed = MessageParser.ParseBMessage(BMessageBuilder.BuildSms("+12125550100", "Round trip"));

        Assert.Equal("SMS_GSM", parsed["type"]);
        Assert.Equal("UNREAD", parsed["status"]);
        Assert.Equal("telecom/msg/outbox", parsed["folder"]);
        Assert.Equal("Round trip", parsed["body"]);
        Assert.Equal("+12125550100", parsed["recipient_tel"]);
    }
}

public class MessageParserTests
{
    private const string InboundSms = """
        BEGIN:BMSG
        VERSION:1.0
        STATUS:READ
        TYPE:SMS_GSM
        FOLDER:telecom/msg/inbox
        BEGIN:VCARD
        VERSION:2.1
        N:Doe;Jane
        FN:Jane Doe
        TEL:+12125550100
        END:VCARD
        BEGIN:BENV
        BEGIN:VCARD
        VERSION:2.1
        TEL:+12125550999
        END:VCARD
        BEGIN:BBODY
        CHARSET:UTF-8
        LENGTH:22
        BEGIN:MSG
        Date: Mon, 14 Sep 2026 10:15:00
        Subject: Quote request
        Please send a quote.
        END:MSG
        END:BBODY
        END:BENV
        END:BMSG
        """;

    [Fact]
    public void AnEmptyBodyIsReportedRatherThanGuessed()
    {
        foreach (var empty in new[] { "", "   ", null })
        {
            var parsed = MessageParser.ParseBMessage(empty!);
            Assert.Equal("EMPTY_BODY", parsed["parse_status"]);
            Assert.False(parsed.ContainsKey("body"));
        }
    }

    [Fact]
    public void AnInboundSmsYieldsSenderRecipientAndBody()
    {
        var parsed = MessageParser.ParseBMessage(InboundSms);

        Assert.Equal("BODY_PRESENT", parsed["parse_status"]);
        Assert.Equal("SMS_GSM", parsed["type"]);
        Assert.Equal("READ", parsed["status"]);
        Assert.Equal("telecom/msg/inbox", parsed["folder"]);
        Assert.Equal("+12125550100", parsed["originator_tel"]);
        Assert.Equal("Jane Doe", parsed["originator_name"]);
        Assert.Equal("+12125550999", parsed["recipient_tel"]);
        Assert.Contains("Please send a quote.", parsed["body"]);
    }

    [Fact]
    public void EnvelopeHeadersAreReadOnlyFromOutsideTheMessageBody()
    {
        // Header-looking lines inside BEGIN:MSG belong to the text the sender
        // typed. They stay in the body and must not become envelope metadata.
        var inBodyOnly = MessageParser.ParseBMessage(InboundSms);
        Assert.False(inBodyOnly.ContainsKey("date"));
        Assert.False(inBodyOnly.ContainsKey("subject"));
        Assert.Contains("Subject: Quote request", inBodyOnly["body"]);

        const string withEnvelopeHeaders = """
            BEGIN:BMSG
            TYPE:SMS_GSM
            Date: Mon, 14 Sep 2026 10:15:00
            Subject: Quote request
            From: +12125550100
            To: +12125550999
            BEGIN:MSG
            Subject: not a header
            END:MSG
            END:BMSG
            """;
        var envelope = MessageParser.ParseBMessage(withEnvelopeHeaders);
        Assert.Equal("Mon, 14 Sep 2026 10:15:00", envelope["date"]);
        Assert.Equal("Quote request", envelope["subject"]);
        Assert.Equal("+12125550100", envelope["from"]);
        Assert.Equal("+12125550999", envelope["to"]);
        Assert.Equal("Subject: not a header", envelope["body"]);
    }

    [Fact]
    public void ParsingIsCaseInsensitiveOnKeysAndMarkers()
    {
        var parsed = MessageParser.ParseBMessage("begin:bmsg\r\ntype:SMS_GSM\r\nbegin:msg\r\nhello\r\nend:msg\r\nend:bmsg");
        Assert.Equal("SMS_GSM", parsed["TYPE"]);
        Assert.Equal("hello", parsed["Body"]);
    }

    [Fact]
    public void BothLineEndingStylesAreAccepted()
    {
        var crlf = MessageParser.ParseBMessage("BEGIN:BMSG\r\nBEGIN:MSG\r\ntext\r\nEND:MSG\r\nEND:BMSG");
        var lf = MessageParser.ParseBMessage("BEGIN:BMSG\nBEGIN:MSG\ntext\nEND:MSG\nEND:BMSG");
        var cr = MessageParser.ParseBMessage("BEGIN:BMSG\rBEGIN:MSG\rtext\rEND:MSG\rEND:BMSG");
        Assert.Equal("text", crlf["body"]);
        Assert.Equal("text", lf["body"]);
        Assert.Equal("text", cr["body"]);
    }

    [Fact]
    public void AMessageWithNoBodySectionIsFlaggedNotInvented()
    {
        var parsed = MessageParser.ParseBMessage("BEGIN:BMSG\r\nVERSION:1.0\r\nTYPE:SMS_GSM\r\nEND:BMSG\r\n");
        Assert.False(parsed.ContainsKey("body"));
        Assert.Contains("No BEGIN:MSG", parsed["body_parse_note"]);
        Assert.Equal("BODY_PRESENT", parsed["parse_status"]);
    }

    [Fact]
    public void AMultiLineBodyKeepsItsInternalLineBreaks()
    {
        var parsed = MessageParser.ParseBMessage("BEGIN:BMSG\r\nBEGIN:MSG\r\nline one\r\nline two\r\nEND:MSG\r\nEND:BMSG");
        Assert.Contains("line one", parsed["body"]);
        Assert.Contains("line two", parsed["body"]);
    }

    [Fact]
    public void TheFirstVCardOutsideAnEnvelopeIsTheOriginator()
    {
        const string twoCards = "BEGIN:BMSG\r\nBEGIN:VCARD\r\nTEL:111\r\nEND:VCARD\r\nBEGIN:VCARD\r\nTEL:222\r\nEND:VCARD\r\nEND:BMSG";
        var parsed = MessageParser.ParseBMessage(twoCards);
        Assert.Equal("111", parsed["originator_tel"]);
        Assert.Equal("222", parsed["recipient_tel"]);
        Assert.Equal("111", parsed["tel"]);
    }

    [Fact]
    public void RawLengthIsRecordedForDiagnostics()
    {
        var text = "BEGIN:BMSG\r\nEND:BMSG";
        Assert.Equal(text.Length.ToString(), MessageParser.ParseBMessage(text)["raw_length"]);
    }
}

public class MessageHistoryStoreTests : IDisposable
{
    private readonly string _folder;
    private readonly MessageHistoryStore _store;

    public MessageHistoryStoreTests()
    {
        _folder = Path.Combine(Path.GetTempPath(), "phone-engine-tests", Guid.NewGuid().ToString("N"));
        _store = new MessageHistoryStore(new DiagnosticLogger(), _folder);
    }

    public void Dispose()
    {
        Microsoft.Data.Sqlite.SqliteConnection.ClearAllPools();
        try { Directory.Delete(_folder, recursive: true); } catch (IOException) { }
    }

    private static EngineMessage Message(string handle, string folder = "Inbox", string device = "dev-1", string date = "2026-09-14T10:00:00.0000000+00:00", string body = "hello")
        => new()
        {
            Handle = handle,
            Folder = folder,
            DeviceId = device,
            DeviceName = "Test Phone",
            Type = "SMS_GSM",
            Status = "READ",
            From = "+12125550100",
            To = "+12125550999",
            Date = date,
            Subject = "s",
            Body = body,
            RawBMessage = "BEGIN:BMSG",
            Parsed = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) { ["type"] = "SMS_GSM" },
        };

    [Fact]
    public void TheDatabaseAndSchemaAreCreatedOnConstruction()
    {
        Assert.True(File.Exists(_store.DatabasePath));
        Assert.Empty(_store.Load());
    }

    [Fact]
    public void AMessageRoundTripsWithEveryFieldIntact()
    {
        _store.Upsert(new[] { Message("h1") });
        var loaded = Assert.Single(_store.Load());

        Assert.Equal("h1", loaded.Handle);
        Assert.Equal("Inbox", loaded.Folder);
        Assert.Equal("dev-1", loaded.DeviceId);
        Assert.Equal("Test Phone", loaded.DeviceName);
        Assert.Equal("SMS_GSM", loaded.Type);
        Assert.Equal("READ", loaded.Status);
        Assert.Equal("+12125550100", loaded.From);
        Assert.Equal("+12125550999", loaded.To);
        Assert.Equal("hello", loaded.Body);
        Assert.Equal("BEGIN:BMSG", loaded.RawBMessage);
        Assert.Equal("SMS_GSM", loaded.Parsed["type"]);
        Assert.Equal("Loaded from persistent message history", loaded.Result);
    }

    [Fact]
    public void UpsertingTheSameHandleUpdatesRatherThanDuplicates()
    {
        _store.Upsert(new[] { Message("h1", body: "first") });
        _store.Upsert(new[] { Message("h1", body: "second") });

        var loaded = Assert.Single(_store.Load());
        Assert.Equal("second", loaded.Body);
    }

    [Fact]
    public void TheSameHandleInADifferentFolderOrDeviceIsADistinctRow()
    {
        _store.Upsert(new[]
        {
            Message("h1", folder: "Inbox", device: "dev-1"),
            Message("h1", folder: "Sent", device: "dev-1"),
            Message("h1", folder: "Inbox", device: "dev-2"),
        });
        Assert.Equal(3, _store.Load().Count);
    }

    [Fact]
    public void LoadReturnsNewestFirstSoTheLimitKeepsRecentMessages()
    {
        _store.Upsert(new[]
        {
            Message("old", date: "2026-01-01T00:00:00.0000000+00:00"),
            Message("newest", date: "2026-09-14T00:00:00.0000000+00:00"),
            Message("middle", date: "2026-05-01T00:00:00.0000000+00:00"),
        });

        Assert.Equal(new[] { "newest", "middle", "old" }, _store.Load().Select(m => m.Handle).ToArray());
        Assert.Equal(new[] { "newest" }, _store.Load(1).Select(m => m.Handle).ToArray());
    }

    [Fact]
    public void TheLoadLimitIsClampedToASaneRange()
    {
        _store.Upsert(Enumerable.Range(0, 5).Select(index => Message($"h{index}", date: $"2026-09-0{index + 1}T00:00:00.0000000+00:00")).ToArray());
        Assert.Single(_store.Load(0));            // clamped up to 1
        Assert.Single(_store.Load(-100));
        Assert.Equal(5, _store.Load(999999).Count); // clamped down to 10000
    }

    [Fact]
    public void DeleteRemovesOnlyTheNamedRows()
    {
        _store.Upsert(new[] { Message("h1"), Message("h2"), Message("h3") });
        _store.Delete(new[] { Message("h2") });

        Assert.Equal(new[] { "h1", "h3" }, _store.Load().Select(m => m.Handle).OrderBy(h => h).ToArray());
    }

    [Fact]
    public void ReopenedHistoryFiltersDeviceBeforeLimitAndKeepsExactIdentity()
    {
        _store.Upsert(new[]
        {
            Message("other-2", device: "other", date: "2026-12-18T17:00:00Z"),
            Message("other-1", device: "other", date: "2026-12-18T16:00:00Z"),
            Message("selected-2", device: "selected", date: "2026-12-18T15:00:00Z"),
            Message("selected-1", device: "selected", date: "2026-12-18T14:00:00Z"),
            Message("case-distinct", device: "SELECTED", date: "2026-12-18T18:00:00Z")
        });
        var reopened = new MessageHistoryStore(new DiagnosticLogger(), _folder);
        Assert.Equal(new[] { "selected-2", "selected-1" }, reopened.Load(2, "selected").Select(m => m.Handle).ToArray());
        Assert.Empty(reopened.Load(2, "missing"));
    }

    [Fact]
    public void PersistentLimitUsesActualTimestampRatherThanLexicalDate()
    {
        _store.Upsert(new[]
        {
            Message("later", date: "2026-12-18T10:30:00-05:00"),
            Message("earlier", date: "20261218T150000Z"),
            Message("invalid", date: "not-a-timestamp")
        });
        Assert.Equal("later", Assert.Single(_store.Load(1, "dev-1")).Handle);
        Assert.Equal(new[] { "later", "earlier", "invalid" }, _store.Load(3, "dev-1").Select(m => m.Handle).ToArray());
        Assert.Equal(TimeSpan.Zero, EngineHost.ParseTimestamp("20261218T150000Z")!.Value.Offset);
    }

    [Fact]
    public void OldAcceptedEvidenceRemainsEligibleBeyondStartupHistoryWindow()
    {
        var old = Message("local-sent-map-native-1", folder: "Sent", date: "2026-09-01T00:00:00Z");
        var other = Message("local-sent-map-native-1", folder: "Sent", device: "other", date: "2026-09-01T00:00:00Z");
        var unmapped = Message("local-sent-unmapped", folder: "Sent", date: "2026-09-01T00:00:00Z");
        _store.Upsert(new[] { old, other, unmapped });
        _store.Upsert(Enumerable.Range(0, 2001).Select(i => Message("new-" + i, date: "2026-12-18T00:00:00Z")));
        var reopened = new MessageHistoryStore(new DiagnosticLogger(), _folder);
        Assert.DoesNotContain(reopened.Load(), row => row.Handle == old.Handle);
        var confirmed = Message("native-1", folder: "Sent", date: "2026-12-18T00:01:00Z");
        var candidates = reopened.LoadPendingSent("dev-1");
        Assert.Equal(old.Handle, Assert.Single(candidates).Handle);
        var reconciled = candidates.Where(row => EngineHost.IsReconciledProvisional(row, new[] { confirmed })).ToArray();
        Assert.Single(reconciled);
        reopened.Reconcile(new[] { confirmed }, reconciled);
        Assert.Empty(reopened.LoadPendingSent("dev-1"));
        Assert.Single(reopened.LoadPendingSent("other"));
    }

    [Fact]
    public void ReconciliationRollsBackProvisionalDeletionWhenConfirmedInsertFails()
    {
        var provisional = Message("local-sent-1", folder: "Sent");
        var confirmed = Message("confirmed-1", folder: "Sent");
        _store.Upsert(new[] { provisional, Message("unrelated") });
        using (var connection = new Microsoft.Data.Sqlite.SqliteConnection($"Data Source={_store.DatabasePath}"))
        {
            connection.Open();
            using var command = connection.CreateCommand();
            command.CommandText = "CREATE TRIGGER fail_insert BEFORE INSERT ON message_history WHEN NEW.handle = 'confirmed-1' BEGIN SELECT RAISE(ABORT, 'synthetic insert failure'); END;";
            command.ExecuteNonQuery();
            Assert.Throws<Microsoft.Data.Sqlite.SqliteException>(() => _store.Reconcile(new[] { confirmed }, new[] { provisional }));
            Assert.Equal(new[] { "local-sent-1", "unrelated" }, _store.Load().Select(m => m.Handle).OrderBy(h => h).ToArray());
            command.CommandText = "DROP TRIGGER fail_insert;";
            command.ExecuteNonQuery();
        }
        _store.Reconcile(new[] { confirmed }, new[] { provisional });
        _store.Reconcile(new[] { confirmed }, new[] { provisional });
        var reopened = new MessageHistoryStore(new DiagnosticLogger(), _folder);
        Assert.Equal(new[] { "confirmed-1", "unrelated" }, reopened.Load().Select(m => m.Handle).OrderBy(h => h).ToArray());
    }

    [Fact]
    public void EmptyUpsertAndDeleteBatchesAreNoOps()
    {
        _store.Upsert(Array.Empty<EngineMessage>());
        _store.Delete(Array.Empty<EngineMessage>());
        Assert.Empty(_store.Load());
    }

    [Fact]
    public void DeletingAMessageThatWasNeverStoredIsHarmless()
    {
        _store.Upsert(new[] { Message("h1") });
        _store.Delete(new[] { Message("does-not-exist") });
        Assert.Single(_store.Load());
    }

    [Fact]
    public void AMessageWithNoDeviceOrFolderStillGetsAStableKey()
    {
        var message = Message("h1");
        message.DeviceId = "   ";
        message.Folder = "";
        _store.Upsert(new[] { message });

        var loaded = Assert.Single(_store.Load());
        Assert.Equal("unknown-device", loaded.DeviceId);
        Assert.Equal("Inbox", loaded.Folder);
    }

    [Fact]
    public void HistorySurvivesReopeningTheDatabase()
    {
        _store.Upsert(new[] { Message("persisted") });
        var reopened = new MessageHistoryStore(new DiagnosticLogger(), _folder);
        Assert.Equal("persisted", Assert.Single(reopened.Load()).Handle);
    }

    [Fact]
    public void MalformedParsedJsonIsIgnoredInsteadOfFailingTheLoad()
    {
        _store.Upsert(new[] { Message("h1") });
        using (var connection = new Microsoft.Data.Sqlite.SqliteConnection($"Data Source={_store.DatabasePath}"))
        {
            connection.Open();
            using var command = connection.CreateCommand();
            command.CommandText = "UPDATE message_history SET parsed_json = '{not json'";
            command.ExecuteNonQuery();
        }

        var loaded = Assert.Single(_store.Load());
        Assert.Empty(loaded.Parsed);
        Assert.Equal("h1", loaded.Handle);
    }

    [Fact]
    public void NullColumnsLoadAsEmptyStringsRatherThanThrowing()
    {
        _store.Upsert(new[] { Message("h1") });
        using (var connection = new Microsoft.Data.Sqlite.SqliteConnection($"Data Source={_store.DatabasePath}"))
        {
            connection.Open();
            using var command = connection.CreateCommand();
            command.CommandText = "UPDATE message_history SET device_name=NULL, type=NULL, status=NULL, from_value=NULL, to_value=NULL, date_value=NULL, subject=NULL, body=NULL, raw_bmessage=NULL, parsed_json=NULL";
            command.ExecuteNonQuery();
        }

        var loaded = Assert.Single(_store.Load());
        Assert.Equal(string.Empty, loaded.Body);
        Assert.Equal(string.Empty, loaded.DeviceName);
        Assert.Empty(loaded.Parsed);
    }

    [Fact]
    public void ALargeBatchIsWrittenInOneTransaction()
    {
        var batch = Enumerable.Range(0, 500)
            .Select(index => Message($"h{index:D4}", date: $"2026-09-14T{index % 24:D2}:00:00.0000000+00:00"))
            .ToArray();

        _store.Upsert(batch);
        Assert.Equal(500, _store.Load(1000).Count);
    }

    [Fact]
    public void ValuesThatLookLikeSqlAreStoredLiterallyNotExecuted()
    {
        var injection = Message("h'1; DROP TABLE message_history; --", body: "'; DELETE FROM message_history; --");
        _store.Upsert(new[] { injection });

        var loaded = Assert.Single(_store.Load());
        Assert.Equal("h'1; DROP TABLE message_history; --", loaded.Handle);
        Assert.Equal("'; DELETE FROM message_history; --", loaded.Body);
    }
}


public class SelectedMessageCacheTests
{
    [Fact]
    public void SelectedHandsetIsFilteredBeforeTheRecentLimit()
    {
        var rows = new[]
        {
            new EngineMessage { DeviceId = "other", Handle = "4", Date = "2026-12-18T15:00:00Z" },
            new EngineMessage { DeviceId = "other", Handle = "3", Date = "2026-12-18T14:00:00Z" },
            new EngineMessage { DeviceId = "selected-phone", Handle = "2", Date = "2026-12-18T13:00:00Z" },
            new EngineMessage { DeviceId = "selected-phone", Handle = "1", Date = "2026-12-18T12:00:00Z" }
        };
        Assert.Equal(new[] { "2", "1" }, EngineHost.SelectMessageRows(rows, 2, "selected-phone").Select(row => row.Handle));
        Assert.Equal(new[] { "4", "3" }, EngineHost.SelectMessageRows(rows, 2, null).Select(row => row.Handle));
        Assert.Empty(EngineHost.SelectMessageRows(rows, 2, "missing"));
        Assert.Empty(EngineHost.SelectMessageRows(rows, 2, ""));
    }
}
