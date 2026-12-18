namespace PhoneEngine.Models;

public sealed class EngineMessage
{
    public string Handle { get; set; } = string.Empty;
    public string Folder { get; set; } = "Inbox";
    public string DeviceId { get; set; } = string.Empty;
    public string DeviceName { get; set; } = string.Empty;
    public string Type { get; set; } = string.Empty;
    public string Status { get; set; } = string.Empty;
    public string From { get; set; } = string.Empty;
    public string To { get; set; } = string.Empty;
    public string Date { get; set; } = string.Empty;
    public string Subject { get; set; } = string.Empty;
    public string Body { get; set; } = string.Empty;
    public string RawBMessage { get; set; } = string.Empty;
    public Dictionary<string, string> Parsed { get; set; } = new(StringComparer.OrdinalIgnoreCase);
    public string Result { get; set; } = string.Empty;
}
