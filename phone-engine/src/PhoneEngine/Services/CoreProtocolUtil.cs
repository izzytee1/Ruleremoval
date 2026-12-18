using System.Buffers.Binary;

namespace PhoneEngine.Services;

internal static class CoreProtocolUtil
{
    public static byte[] GuidToNetworkBytes(Guid guid)
    {
        var text = guid.ToString("N");
        var bytes = new byte[16];
        for (var i = 0; i < bytes.Length; i++)
        {
            bytes[i] = Convert.ToByte(text.Substring(i * 2, 2), 16);
        }
        return bytes;
    }

    public static void PatchObexLength(MemoryStream stream)
    {
        var length = checked((ushort)stream.Length);
        BinaryPrimitives.WriteUInt16BigEndian(stream.GetBuffer().AsSpan(1, 2), length);
    }

    /// <summary>Single masking implementation for every layer that logs a number.</summary>
    public static string MaskPhone(string value)
    {
        var digits = new string((value ?? string.Empty).Where(char.IsDigit).ToArray());
        return digits.Length <= 4 ? value ?? string.Empty : new string('•', digits.Length - 4) + digits[^4..];
    }

    public static async Task<T> WithTimeout<T>(Task<T> task, TimeSpan timeout, CancellationToken cancellationToken)
    {
        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        var delay = Task.Delay(timeout, timeoutCts.Token);
        var completed = await Task.WhenAny(task, delay);
        if (completed == delay)
        {
            cancellationToken.ThrowIfCancellationRequested();
            throw new TimeoutException($"Operation timed out after {timeout.TotalSeconds:0.0}s.");
        }

        timeoutCts.Cancel();
        return await task;
    }

    public static async Task WithTimeout(Task task, TimeSpan timeout, CancellationToken cancellationToken)
    {
        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        var delay = Task.Delay(timeout, timeoutCts.Token);
        var completed = await Task.WhenAny(task, delay);
        if (completed == delay)
        {
            cancellationToken.ThrowIfCancellationRequested();
            throw new TimeoutException($"Operation timed out after {timeout.TotalSeconds:0.0}s.");
        }

        timeoutCts.Cancel();
        await task;
    }
}
