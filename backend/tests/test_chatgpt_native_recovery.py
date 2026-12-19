"""Native routing and HFP recovery source contracts; not hardware tests."""
from pathlib import Path
import unittest

SERVICES = Path(__file__).resolve().parents[2] / "phone-engine/src/PhoneEngine/Services"


class NativeRecoveryContracts(unittest.TestCase):
    def test_history_reads_do_not_change_dispatch_selection(self):
        host = (SERVICES / "EngineHost.cs").read_text()
        for method in ("RefreshInboxAsync", "RefreshPbapAsync"):
            body = host.split(f"private async Task<object> {method}(", 1)[1]
            self.assertIn("SelectDeviceAsync(deviceMode, updateSelection: false)", body.split("private ", 1)[0])
        selection = host.split("private async Task<DeviceRecord?> SelectDeviceAsync", 1)[1].split("private static bool IsRoundRobinMode", 1)[0]
        self.assertLess(selection.index("await RefreshDevicesCoreAsync()"), selection.index("_bluetooth.CurrentDevices"))
        self.assertLess(selection.index("if (chosen is null || !updateSelection) return chosen;"), selection.index("_preferredDeviceId = chosen.Id"))

    def test_failed_hfp_connection_and_command_discard_transport(self):
        source = (SERVICES / "HfpDialerClient.cs").read_text()
        for method, end in (("public async Task ConnectAsync", "private async Task<Windows."), ("private async Task<string> SendAtAsync", "private async Task<string> ReadAtResponseAsync")):
            body = source.split(method, 1)[1].split(end, 1)[0]
            self.assertRegex(body, r"catch\s*\{[^}]*DisconnectCore\(\);\s*throw;\s*\}")
        cleanup = source.split("private void DisconnectCore()", 1)[1].split("private async Task<string> SendAtAsync", 1)[0]
        self.assertLess(cleanup.index("_socket = null;"), cleanup.index("reader?.Dispose()"))
        self.assertLess(cleanup.index("_connectedDeviceId = null;"), cleanup.index("reader?.Dispose()"))
        self.assertEqual(source.count("_writer!.WriteBytes(bytes);"), 1)
