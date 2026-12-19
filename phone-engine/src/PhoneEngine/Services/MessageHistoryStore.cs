using System.Text.Json;
using Microsoft.Data.Sqlite;
using PhoneEngine.Models;

namespace PhoneEngine.Services;

public sealed class MessageHistoryStore
{
    private readonly DiagnosticLogger _log;
    public string DatabasePath { get; }

    /// <param name="dataFolder">Overrides the default local-profile folder. Used by tests.</param>
    public MessageHistoryStore(DiagnosticLogger log, string? dataFolder = null)
    {
        _log = log;
        var folder = dataFolder ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PhoneEngine", "Data");
        Directory.CreateDirectory(folder);
        DatabasePath = Path.Combine(folder, "message-history.sqlite");
        EnsureSchema();
    }

    private void EnsureSchema()
    {
        using var connection = new SqliteConnection($"Data Source={DatabasePath}");
        connection.Open();
        using var command = connection.CreateCommand();
        command.CommandText = @"
CREATE TABLE IF NOT EXISTS message_history (
    device_id TEXT NOT NULL,
    device_name TEXT,
    folder TEXT NOT NULL,
    handle TEXT NOT NULL,
    type TEXT,
    status TEXT,
    from_value TEXT,
    to_value TEXT,
    date_value TEXT,
    subject TEXT,
    body TEXT,
    raw_bmessage TEXT,
    parsed_json TEXT,
    updated_at TEXT,
    PRIMARY KEY (device_id, folder, handle)
);";
        command.ExecuteNonQuery();
    }

    public void Upsert(IEnumerable<EngineMessage> messages)
        => Reconcile(messages, Array.Empty<EngineMessage>());

    public void Delete(IEnumerable<EngineMessage> messages)
        => Reconcile(Array.Empty<EngineMessage>(), messages);

    // A locally accepted SMS is evidence until its native sent-history row
    // is durably stored. Remove provisional rows and write confirmed rows
    // together, so a failure or restart cannot leave neither copy.
    public void Reconcile(IEnumerable<EngineMessage> messages, IEnumerable<EngineMessage> reconciled)
    {
        var rows = messages.ToArray();
        var removals = reconciled.ToArray();
        if (rows.Length == 0 && removals.Length == 0) return;
        using var connection = new SqliteConnection($"Data Source={DatabasePath}");
        connection.Open();
        using var transaction = connection.BeginTransaction();
        foreach (var message in removals)
        {
            using var command = connection.CreateCommand();
            command.Transaction = transaction;
            command.CommandText = "DELETE FROM message_history WHERE device_id=$deviceId AND folder=$folder AND handle=$handle";
            command.Parameters.AddWithValue("$deviceId", message.DeviceId);
            command.Parameters.AddWithValue("$folder", message.Folder);
            command.Parameters.AddWithValue("$handle", message.Handle);
            command.ExecuteNonQuery();
        }
        foreach (var message in rows)
        {
            using var command = connection.CreateCommand();
            command.Transaction = transaction;
            command.CommandText = @"
INSERT INTO message_history
(device_id, device_name, folder, handle, type, status, from_value, to_value, date_value, subject, body, raw_bmessage, parsed_json, updated_at)
VALUES ($deviceId, $deviceName, $folder, $handle, $type, $status, $from, $to, $date, $subject, $body, $raw, $parsed, $updated)
ON CONFLICT(device_id, folder, handle) DO UPDATE SET
    device_name=excluded.device_name,
    type=excluded.type,
    status=excluded.status,
    from_value=excluded.from_value,
    to_value=excluded.to_value,
    date_value=excluded.date_value,
    subject=excluded.subject,
    body=excluded.body,
    raw_bmessage=excluded.raw_bmessage,
    parsed_json=excluded.parsed_json,
    updated_at=excluded.updated_at;";
            command.Parameters.AddWithValue("$deviceId", string.IsNullOrWhiteSpace(message.DeviceId) ? "unknown-device" : message.DeviceId);
            command.Parameters.AddWithValue("$deviceName", message.DeviceName);
            command.Parameters.AddWithValue("$folder", string.IsNullOrWhiteSpace(message.Folder) ? "Inbox" : message.Folder);
            command.Parameters.AddWithValue("$handle", message.Handle);
            command.Parameters.AddWithValue("$type", message.Type);
            command.Parameters.AddWithValue("$status", message.Status);
            command.Parameters.AddWithValue("$from", message.From);
            command.Parameters.AddWithValue("$to", message.To);
            command.Parameters.AddWithValue("$date", message.Date);
            command.Parameters.AddWithValue("$subject", message.Subject);
            command.Parameters.AddWithValue("$body", message.Body);
            command.Parameters.AddWithValue("$raw", message.RawBMessage);
            command.Parameters.AddWithValue("$parsed", JsonSerializer.Serialize(message.Parsed));
            command.Parameters.AddWithValue("$updated", DateTimeOffset.Now.ToString("O"));
            command.ExecuteNonQuery();
        }
        transaction.Commit();
        _log.Info("MESSAGES", $"Saved {rows.Length} message row(s) to persistent history; removed {removals.Length} reconciled row(s).");
    }

    internal HashSet<(string Folder, string Handle)> KnownMessageKeys(string deviceId)
    {
        var keys = new HashSet<(string Folder, string Handle)>();
        using var connection = new SqliteConnection($"Data Source={DatabasePath}");
        connection.Open();
        using var command = connection.CreateCommand();
        command.CommandText = "SELECT folder, handle FROM message_history WHERE device_id = $deviceId";
        command.Parameters.AddWithValue("$deviceId", deviceId);
        using var reader = command.ExecuteReader();
        while (reader.Read())
            keys.Add((reader.GetString(0), reader.GetString(1)));
        return keys;
    }

    public IReadOnlyList<EngineMessage> Load(int limit = 2000, string? deviceId = null)
        => ReadHistory(Math.Clamp(limit, 1, 10000), deviceId, pendingOnly: false);

    // Reconciliation is not a display read. A provisional message must
    // remain eligible after it falls outside the recent-history window.
    internal IReadOnlyList<EngineMessage> LoadPendingSent(string deviceId)
        => ReadHistory(-1, deviceId, pendingOnly: true);

    private IReadOnlyList<EngineMessage> ReadHistory(int limit, string? deviceId, bool pendingOnly)
    {
        var messages = new List<EngineMessage>();
        using var connection = new SqliteConnection($"Data Source={DatabasePath}");
        connection.Open();
        connection.CreateFunction<string?, long>("phone_timestamp", value => EngineHost.ParseTimestamp(value ?? string.Empty)?.UtcDateTime.Ticks ?? long.MinValue);
        using var command = connection.CreateCommand();
        command.CommandText = @"
SELECT device_id,device_name,folder,handle,type,status,from_value,to_value,date_value,subject,body,raw_bmessage,parsed_json
FROM message_history
WHERE ($deviceId IS NULL OR device_id = $deviceId)
AND ($pendingOnly = 0 OR (folder = 'Sent' AND handle LIKE 'local-sent-map-%'))
ORDER BY phone_timestamp(date_value) DESC, date_value DESC, updated_at DESC
LIMIT $limit";
        command.Parameters.AddWithValue("$deviceId", (object?)deviceId ?? DBNull.Value);
        command.Parameters.AddWithValue("$pendingOnly", pendingOnly ? 1 : 0);
        command.Parameters.AddWithValue("$limit", limit);
        using var reader = command.ExecuteReader();
        while (reader.Read())
        {
            Dictionary<string, string> parsed;
            try
            {
                parsed = JsonSerializer.Deserialize<Dictionary<string, string>>(reader.IsDBNull(12) ? "{}" : reader.GetString(12))
                    ?? new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            }
            catch (JsonException ex)
            {
                _log.Warn("MESSAGES", $"Ignoring malformed parsed_json row: {ex.Message}");
                parsed = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            }
            messages.Add(new EngineMessage
            {
                DeviceId = reader.IsDBNull(0) ? string.Empty : reader.GetString(0),
                DeviceName = reader.IsDBNull(1) ? string.Empty : reader.GetString(1),
                Folder = reader.IsDBNull(2) ? "Inbox" : reader.GetString(2),
                Handle = reader.IsDBNull(3) ? string.Empty : reader.GetString(3),
                Type = reader.IsDBNull(4) ? string.Empty : reader.GetString(4),
                Status = reader.IsDBNull(5) ? string.Empty : reader.GetString(5),
                From = reader.IsDBNull(6) ? string.Empty : reader.GetString(6),
                To = reader.IsDBNull(7) ? string.Empty : reader.GetString(7),
                Date = reader.IsDBNull(8) ? string.Empty : reader.GetString(8),
                Subject = reader.IsDBNull(9) ? string.Empty : reader.GetString(9),
                Body = reader.IsDBNull(10) ? string.Empty : reader.GetString(10),
                RawBMessage = reader.IsDBNull(11) ? string.Empty : reader.GetString(11),
                Parsed = parsed,
                Result = "Loaded from persistent message history"
            });
        }
        return messages;
    }

}
