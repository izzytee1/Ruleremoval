using System.Text;

namespace PhoneEngine.Services;

public static class MessageParser
{
    public static Dictionary<string, string> ParseBMessage(string bMessage)
    {
        var parsed = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (string.IsNullOrWhiteSpace(bMessage))
        {
            parsed["parse_status"] = "EMPTY_BODY";
            return parsed;
        }

        parsed["parse_status"] = "BODY_PRESENT";
        parsed["raw_length"] = bMessage.Length.ToString();
        var lines = bMessage.Replace("\r\n", "\n").Replace('\r', '\n').Split('\n');
        var body = new StringBuilder();
        var inBody = false;
        var inEnvelope = false;
        var inVCard = false;
        string currentVCardTel = string.Empty;
        string currentVCardName = string.Empty;
        var vCardIndex = 0;

        foreach (var rawLine in lines)
        {
            var line = rawLine.TrimEnd();
            if (line.Equals("BEGIN:BENV", StringComparison.OrdinalIgnoreCase)) inEnvelope = true;
            else if (line.Equals("END:BENV", StringComparison.OrdinalIgnoreCase)) inEnvelope = false;

            if (line.Equals("BEGIN:VCARD", StringComparison.OrdinalIgnoreCase))
            {
                inVCard = true;
                currentVCardTel = string.Empty;
                currentVCardName = string.Empty;
                continue;
            }
            if (line.Equals("END:VCARD", StringComparison.OrdinalIgnoreCase))
            {
                if (inVCard)
                {
                    vCardIndex++;
                    var prefix = inEnvelope ? "recipient" : vCardIndex == 1 ? "originator" : "recipient";
                    if (!string.IsNullOrWhiteSpace(currentVCardTel)) parsed[prefix + "_tel"] = currentVCardTel;
                    if (!string.IsNullOrWhiteSpace(currentVCardName)) parsed[prefix + "_name"] = currentVCardName;
                }
                inVCard = false;
                continue;
            }

            if (!inBody && !inVCard)
            {
                if (line.StartsWith("VERSION:", StringComparison.OrdinalIgnoreCase)) parsed["version"] = line[8..].Trim();
                else if (line.StartsWith("STATUS:", StringComparison.OrdinalIgnoreCase)) parsed["status"] = line[7..].Trim();
                else if (line.StartsWith("TYPE:", StringComparison.OrdinalIgnoreCase)) parsed["type"] = line[5..].Trim();
                else if (line.StartsWith("FOLDER:", StringComparison.OrdinalIgnoreCase)) parsed["folder"] = line[7..].Trim();
                else if (line.StartsWith("Date:", StringComparison.OrdinalIgnoreCase)) parsed["date"] = line[5..].Trim();
                else if (line.StartsWith("From:", StringComparison.OrdinalIgnoreCase)) parsed["from"] = line[5..].Trim();
                else if (line.StartsWith("To:", StringComparison.OrdinalIgnoreCase)) parsed["to"] = line[3..].Trim();
                else if (line.StartsWith("Subject:", StringComparison.OrdinalIgnoreCase)) parsed["subject"] = line[8..].Trim();
            }

            if (inVCard)
            {
                var colon = line.IndexOf(':');
                if (colon > 0)
                {
                    var key = line[..colon];
                    var value = line[(colon + 1)..].Trim();
                    if (key.StartsWith("TEL", StringComparison.OrdinalIgnoreCase) && string.IsNullOrWhiteSpace(currentVCardTel)) currentVCardTel = value;
                    if (key.StartsWith("FN", StringComparison.OrdinalIgnoreCase) && string.IsNullOrWhiteSpace(currentVCardName)) currentVCardName = value;
                    if (key.StartsWith("TEL", StringComparison.OrdinalIgnoreCase) && !parsed.ContainsKey("tel")) parsed["tel"] = value;
                }
            }

            if (line.Equals("BEGIN:MSG", StringComparison.OrdinalIgnoreCase))
            {
                inBody = true;
                continue;
            }
            if (line.Equals("END:MSG", StringComparison.OrdinalIgnoreCase))
            {
                inBody = false;
                continue;
            }
            if (inBody) body.AppendLine(rawLine);
        }

        var bodyText = body.ToString().Trim();
        if (!string.IsNullOrWhiteSpace(bodyText)) parsed["body"] = bodyText;
        if (!parsed.ContainsKey("body")) parsed["body_parse_note"] = "No BEGIN:MSG/END:MSG body section was found.";
        return parsed;
    }
}
