using PhoneEngine.Models;

namespace PhoneEngine.Services;

public sealed class DiagnosticLogger
{
    private const int MaxRetainedEntries = 5000;
    private readonly object _gate = new();
    private readonly List<DiagnosticLogEntry> _entries = new();

    public IReadOnlyList<DiagnosticLogEntry> Entries
    {
        get
        {
            lock (_gate) return _entries.ToArray();
        }
    }

    public void Info(string source, string message) => Add("INFO", source, message);
    public void Warn(string source, string message) => Add("WARN", source, message);
    public void Error(string source, string message) => Add("ERROR", source, message);
    public void Debug(string source, string message) => Add("DEBUG", source, message);

    private void Add(string level, string source, string message)
    {
        var entry = new DiagnosticLogEntry(DateTimeOffset.Now, level, source, message);
        lock (_gate)
        {
            _entries.Add(entry);
            // The engine runs unattended for days; retain a bounded tail.
            if (_entries.Count > MaxRetainedEntries)
            {
                _entries.RemoveRange(0, _entries.Count - MaxRetainedEntries);
            }
        }
    }
}
