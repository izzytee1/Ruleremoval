using PhoneEngine.Services;

namespace PhoneEngine;

internal static class Program
{
    [STAThread]
    private static async Task<int> Main(string[] args)
    {
        // Find an initialized checkout even when started from the build output.
        for (DirectoryInfo? directory = new DirectoryInfo(AppContext.BaseDirectory); directory is not null; directory = directory.Parent)
        {
            var profile = Path.Combine(directory.FullName, ".instance", "profile.json");
            if (!File.Exists(profile)) continue;
            using var document = System.Text.Json.JsonDocument.Parse(File.ReadAllText(profile));
            if (document.RootElement.GetProperty("id").GetString() != Environment.GetEnvironmentVariable("IPHONELINK_INSTANCE_ID"))
            {
                Console.Error.WriteLine("Use tools/instance.py run phone for this initialized installation");
                return 1;
            }
            break;
        }
        var url = GetOption(args, "--url") ?? Environment.GetEnvironmentVariable("PHONE_ENGINE_URL") ?? "http://127.0.0.1:8765/";
        var relayUrl = GetOption(args, "--relay-url") ?? Environment.GetEnvironmentVariable("PHONE_ENGINE_RELAY_URL");
        try
        {
            var crmSession = string.IsNullOrWhiteSpace(relayUrl) ? null : await CrmRelaySession.SignInAsync(relayUrl);
            using var host = new EngineHost(url, relayUrl, crmSession);
            await host.StartAsync();
            Console.WriteLine($"Phone engine ready at {host.BridgeUrl}");
            Console.WriteLine($"Token file: {host.TokenFilePath}");
            if (!string.IsNullOrWhiteSpace(relayUrl)) Console.WriteLine($"Relaying to {relayUrl}");

            var done = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            Console.CancelKeyPress += (_, e) =>
            {
                e.Cancel = true;
                done.TrySetResult(true);
            };
            AppDomain.CurrentDomain.ProcessExit += (_, _) => done.TrySetResult(true);
            await done.Task;
            return 0;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine(ex);
            return 1;
        }
    }

    private static string? GetOption(string[] args, string name)
    {
        for (var i = 0; i < args.Length - 1; i++)
            if (args[i].Equals(name, StringComparison.OrdinalIgnoreCase)) return args[i + 1];
        return null;
    }
}
