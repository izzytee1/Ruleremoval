"""Source-level contracts for the Build 043 phone-engine repairs.

These are static source assertions. They prove the repaired code is present and
that the removed code is gone. They do NOT exercise Bluetooth: HFP, MAP and PBAP
behaviour against a real phone is only provable on Windows hardware.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "phone-engine" / "src" / "PhoneEngine"


def source(relative):
    return (SRC / relative).read_text(encoding="utf-8")


def all_sources():
    """Checked-in sources only: bin/ and obj/ hold generated build output."""
    return {
        path: path.read_text(encoding="utf-8")
        for path in SRC.rglob("*.cs")
        if not {"bin", "obj"}.intersection(path.relative_to(SRC).parts)
    }


# --------------------------------------------------------------------------
# Debug code removed from the hot protocol path
# --------------------------------------------------------------------------

def test_per_byte_protocol_logging_is_gone():
    """One log entry per transmitted byte made the packet log grow without bound."""
    text = source("Services/MapSessionClient.cs")
    assert "TX Byte" not in text
    assert "RX Byte" not in text
    assert 'AddStatus("OBEX", operation + " TX"' in text


def test_the_packet_log_is_bounded_and_uses_trim_safe_sequencing():
    text = source("Services/MapSessionClient.cs")
    assert "MaxRetainedPacketLogEntries" in text
    assert "_evictedPacketCount" in text
    assert "public long PacketLogSequence" in text
    assert "public IReadOnlyList<PacketLogEntry> PacketLogSince(long sequence)" in text
    # Retention must never be able to shift a window a caller already captured.
    assert "_packetLog.RemoveRange(0, excess);" in text
    assert "_evictedPacketCount += excess;" in text


def test_the_diagnostic_log_is_bounded():
    text = source("Services/DiagnosticLogger.cs")
    assert "MaxRetainedEntries" in text
    assert "_entries.RemoveRange(0, _entries.Count - MaxRetainedEntries)" in text


def test_the_engine_host_reads_the_packet_log_by_sequence_not_index():
    text = source("Services/EngineHost.cs")
    assert "_mapSession.PacketLogSequence" in text
    assert "_mapSession.PacketLogSince(before)" in text
    assert "EntriesSince" not in text


# --------------------------------------------------------------------------
# Concurrency: the bridge serves requests on thread-pool threads
# --------------------------------------------------------------------------

def test_shared_routing_state_is_guarded_by_the_state_lock():
    text = source("Services/EngineHost.cs")
    snapshot = text[text.index("private object BuildDeviceSnapshot()"):text.index("private Task<object> MessagesAsync")]
    assert "lock (_stateGate)" in snapshot
    assert "_deviceSendCounts.GetValueOrDefault(d.Id)" not in snapshot

    select = text[text.index("private async Task<DeviceRecord?> SelectDeviceAsync"):text.index("private async Task EnsureMapSessionForDeviceAsync")]
    assert "lock (_stateGate)" in select
    assert "_roundRobinCursor = (_roundRobinCursor + 1) % connected.Length;" in select

    # Counters now advance only after native sent-history reconciliation,
    # not on provisional acceptance. Ensure the actual write stays locked.
    import re
    assert re.search(r"lock \(_stateGate\)\s*\{\s*foreach \(var confirmed in reconciled\)\s*"
                     r"_deviceSendCounts\[confirmed.DeviceId\] =", text)
    assert text.count("_deviceSendCounts[") == 1
    assert "private int SendCountFor(string deviceId)" in text


def test_the_preferred_device_refresh_takes_the_state_lock():
    text = source("Services/EngineHost.cs")
    refresh = text[text.index("private async Task RefreshDevicesCoreAsync"):text.index("private object BuildDeviceSnapshot")]
    assert "lock (_stateGate)" in refresh


# --------------------------------------------------------------------------
# Multi-phone routing: hangup must name its device
# --------------------------------------------------------------------------

def test_hangup_is_device_aware_end_to_end():
    # Routing (path -> handler, payload field extraction) lives in the
    # command router shared by the local HTTP bridge and the outbound relay;
    # BridgeServer itself only proxies its public Xxx properties into it.
    bridge = source("Services/BridgeServer.cs")
    command_router = source("Services/BridgeCommandRouter.cs")
    host = source("Services/EngineHost.cs")
    assert "public Func<string?, string?, string?, string?, Task<object>>? HangupAsync { get; set; }" in command_router
    assert "public Func<string?, string?, string?, string?, Task<object>>? HangupAsync { get => _router.HangupAsync; set => _router.HangupAsync = value; }" in bridge
    assert 'GetControlDeviceId(payload)' in command_router
    assert 'var literal = Get(payload, "deviceId");' in command_router
    assert 'if (literal is not null) return literal;' in command_router
    assert 'var selector = Get(payload, "device");' in command_router
    assert 'requested is not null && !connectedDeviceId.Equals(requested, StringComparison.Ordinal)' in host
    assert 'deviceId[7..]' not in host
    assert "await HangupAsync(" in command_router
    assert "private async Task<object> HangupAsync(string? deviceId, string? dialAttemptId, string? expectedNumber, string? observedCallId)" in host
    assert "The requested phone does not hold the active HFP call." in host
    assert "_hfpDialer.ConnectedDeviceId" in host


def test_the_backend_names_the_device_when_ending_a_call():
    router = (ROOT / "backend/src/forge_backend/api/router.py").read_text(encoding="utf-8")
    assert 'payload = {"deviceId": call.device_id}' in router
    assert 'payload["dialAttemptId"] = native_dial_attempt_id' in router
    assert 'payload["observedCallId"] = native_call_id' in router
    assert '"/hangup", payload' in router
    assert '"/hold", _native_call_control_payload(call)' in router
    assert '_native_call_control_payload(call, {"digit": data.digit})' in router


# --------------------------------------------------------------------------
# SQLite message history
# --------------------------------------------------------------------------

def test_history_load_orders_before_it_limits():
    text = source("Services/MessageHistoryStore.cs")
    select = text[text.index("SELECT device_id"):text.index('";', text.index("SELECT device_id"))]
    assert "ORDER BY" in select
    assert select.index("ORDER BY") < select.index("LIMIT")
    assert "date_value DESC" in select


def test_history_statements_are_fully_parameterized():
    text = source("Services/MessageHistoryStore.cs")
    # No value is ever concatenated into SQL.
    for statement in re.findall(r'CommandText = @?"(.*?)"', text, re.S):
        assert "{" not in statement, statement
    assert "PRIMARY KEY (device_id, folder, handle)" in text
    for contract in ("EnsureSchema", "Upsert", "Load", "Delete"):
        assert contract in text


# --------------------------------------------------------------------------
# Dead and duplicate code removed
# --------------------------------------------------------------------------

REMOVED_FILES = [
    "Services/ObexRfcommClient.cs",
    "Services/ObexPacketBuilder.cs",
    "Models/ObexProbeResult.cs",
    "Models/ProfileProbe.cs",
]


@pytest.mark.parametrize("relative", REMOVED_FILES)
def test_dead_source_files_are_gone(relative):
    assert not (SRC / relative).exists()


REMOVED_SYMBOLS = [
    "ObexRfcommClient", "ObexPacketBuilder", "ObexProbeResult", "ProfileProbe",
    "ProbeConnectAsync", "ProbeProfilesAsync", "ListAllRfcommServicesAsync",
    "StartScanAsync", "DumpDeviceProperties", "IsScanning", "DeviceListChanged",
    "ExportPacketLog", "ExportSessionReport", "ListMapFoldersAsync",
    "GetMasInstanceInformationAsync", "ListMessagesVariantAsync",
    "ExtractMessageHandles", "SaveToFile", "EntryAdded", "PacketLogged",
    "IdentifyProfile",
]


@pytest.mark.parametrize("symbol", REMOVED_SYMBOLS)
def test_removed_symbols_have_no_remaining_reference(symbol):
    hits = [path.name for path, text in all_sources().items() if symbol in text]
    assert hits == [], f"{symbol} still referenced in {hits}"


def test_exactly_one_phone_masking_implementation_remains():
    definitions = [
        path.name for path, text in all_sources().items()
        if re.search(r"(static )?string MaskPhone\(", text)
    ]
    assert definitions == ["CoreProtocolUtil.cs"]


def test_exactly_one_obex_connect_builder_remains():
    builders = [
        path.name for path, text in all_sources().items()
        if re.search(r"public static byte\[\] Connect\(", text)
    ]
    assert builders == ["ObexMapPacketBuilder.cs"]


def test_every_remaining_service_id_is_used():
    ids = source("Services/BluetoothServiceIds.cs")
    declared = set(re.findall(r"public static readonly Guid (\w+)", ids))
    assert declared
    others = "\n".join(text for path, text in all_sources().items() if path.name != "BluetoothServiceIds.cs")
    unused = sorted(name for name in declared if f"BluetoothServiceIds.{name}" not in others)
    assert unused == []


# --------------------------------------------------------------------------
# Surviving contracts: the feature paths the bridge actually serves
# --------------------------------------------------------------------------

def test_map_session_keeps_its_send_receive_and_reconnect_contracts():
    text = source("Services/MapSessionClient.cs")
    for contract in (
        "ConnectMapRfcommAsync", "ObexConnectAsync", "RunConnectProfilesAsync",
        "SetMapFolderPathAsync", "ListMessagesDetailedVariantAsync", "ReadMessageAsync",
        "PushSmsAsync", "DisconnectAsync", "StartHeartbeat", "StopHeartbeat",
        "RequireConnectionId", "CloseAfterFatalError", "Dispose",
    ):
        assert contract in text, contract
    assert "telecom/msg" in text
    assert "BMessageBuilder.BuildSms" in text
    # The OBEX continue loop keeps its runaway guard.
    assert "continuationCount > 64" in text


def test_pbap_keeps_contacts_and_all_call_history_repositories():
    text = source("Services/PbapDataClient.cs")
    for contract in ("SyncAsync", "PullPhonebookAsync", "ParseContacts", "ParseCalls", "ParseVCard", "ResolveCallName", "ParseCallTimestamp"):
        assert contract in text, contract
    for phonebook in ("telecom/pb.vcf", "telecom/cch.vcf", "telecom/ich.vcf", "telecom/och.vcf", "telecom/mch.vcf"):
        assert phonebook in text, phonebook
    assert "continuationCount > 4096" in text


def test_hfp_keeps_connect_initialize_dial_hangup_and_cleanup():
    text = source("Services/HfpDialerClient.cs")
    for contract in ("ConnectAsync", "InitializeAsync", "DialAsync", "HangUpAsync", "ToggleHoldAsync", "DisconnectAsync", "ATD", "AT+CHUP", "AT+CHLD=2", "EnsureConnected", "Dispose"):
        assert contract in text, contract
    # The validated dial sequence deliberately omits ATE0; only the comment mentions it.
    assert 'SendAtAsync("ATE0"' not in text
    initialize = text.split("public async Task<IReadOnlyList<string>> InitializeAsync", 1)[1].split("public async Task<string> DialAsync", 1)[0]
    assert re.findall(r'SendAtAsync\("([^"]+)"', initialize) == [
        "AT", "AT+BRSF=20", "AT+CIND=?", "AT+CIND?", "AT+CMER=3,0,0,1",
    ]
    assert [command for command in re.findall(r'SendAtAsync\("([^"]+)"', text)] == [
        "AT", "AT+BRSF=20", "AT+CIND=?", "AT+CIND?", "AT+CMER=3,0,0,1", "AT+CLCC", "ATA", "AT+CHUP", "AT+CHUP", "AT+CHLD=2",
    ]


def test_bluetooth_service_keeps_the_paths_the_engine_uses():
    text = source("Services/BluetoothDiagnosticService.cs")
    for contract in ("RefreshPairedDevicesAsync", "GetFirstRfcommServiceAsync", "EnsureBluetoothAdapterAsync", "BuildRecordAsync", "Dispose"):
        assert contract in text, contract
    assert "BluetoothDevice" in text


def test_every_bridge_endpoint_still_has_a_wired_handler():
    command_router = source("Services/BridgeCommandRouter.cs")
    host = source("Services/EngineHost.cs")
    for endpoint in ("/health", "/devices", "/refresh-devices", "/messages", "/refresh-inbox",
                     "/contacts", "/refresh-contacts", "/calls", "/refresh-calls",
                     "/send-sms", "/call", "/hangup", "/hold"):
        assert endpoint in command_router, endpoint
    for delegate in ("HealthAsync", "DevicesAsync", "RefreshDevicesAsync", "MessagesAsync",
                     "RefreshInboxAsync", "ContactsAsync", "RefreshContactsAsync", "CallsAsync",
                     "RefreshCallsAsync", "SendSmsAsync", "CallAsync", "HangupAsync", "HoldAsync"):
        assert f"_bridge.{delegate} =" in host, delegate


def test_the_bridge_stays_local_and_token_protected():
    bridge = source("Services/BridgeServer.cs")
    assert "http://127.0.0.1:8765/" in bridge
    assert "X-Phone-Engine-Token" in bridge
    assert "CryptographicOperations.FixedTimeEquals" in bridge
    # Only health is reachable without the private token.
    assert 'path is not ("" or "health") && !IsAuthorized(context.Request)' in bridge
    assert "existing.Length >= 32" in bridge


def test_no_scanner_module_and_no_product_branding_in_the_engine():
    text = "\n".join(all_sources().values())
    lowered = text.lower()
    assert ("scan" + "ner") not in lowered
    assert ("qik" + "reach") not in lowered
    assert ("qik " + "reach") not in lowered


def test_the_project_is_a_headless_windows_executable_with_no_visual_assets():
    project = source("PhoneEngine.csproj")
    program = source("Program.cs")
    assert "<OutputType>Exe</OutputType>" in project
    assert "net8.0-windows10.0.19041.0" in project
    assert "<EnableWindowsTargeting>true</EnableWindowsTargeting>" in project
    assert "Microsoft.Data.Sqlite" in project
    assert "new EngineHost" in program and "StartAsync" in program
    prohibited = {".html", ".css", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico", ".xaml"}
    engine_root = ROOT / "phone-engine"
    assert [
        path.relative_to(engine_root)
        for path in engine_root.rglob("*")
        if path.is_file()
        and path.suffix.lower() in prohibited
        and not {"bin", "obj"}.intersection(path.relative_to(engine_root).parts)
    ] == []


def test_every_csharp_file_is_namespaced_and_nonempty():
    files = all_sources()
    assert len(files) >= 18
    for path, text in files.items():
        assert text.strip(), path
        assert "namespace PhoneEngine" in text, path


# --------------------------------------------------------------------------
# The C# test project
# --------------------------------------------------------------------------

TEST_PROJECT = ROOT / "phone-engine" / "tests" / "PhoneEngine.Tests"


def test_the_engine_has_a_wired_test_project():
    project = (TEST_PROJECT / "PhoneEngine.Tests.csproj").read_text(encoding="utf-8")
    assert "xunit" in project
    assert "Microsoft.NET.Test.Sdk" in project
    assert r"..\..\src\PhoneEngine\PhoneEngine.csproj" in project
    assert "<TreatWarningsAsErrors>true</TreatWarningsAsErrors>" in project

    engine = source("PhoneEngine.csproj")
    assert '<InternalsVisibleTo Include="PhoneEngine.Tests" />' in engine

    runner = (ROOT / "phone-engine" / "tools" / "test.cmd").read_text(encoding="utf-8")
    assert "dotnet test" in runner


def test_the_test_project_covers_every_platform_neutral_subsystem():
    text = "\n".join(path.read_text(encoding="utf-8") for path in TEST_PROJECT.glob("*.cs"))
    for subject in ("ObexMapPacketBuilder", "ObexPacketParser", "ObexConnectValidator",
                    "BMessageBuilder", "MessageParser", "MessageHistoryStore",
                    "BridgeServer", "DiagnosticLogger", "CoreProtocolUtil"):
        assert subject in text, subject
    # The bridge suite must drive real HTTP rather than call the delegates directly.
    assert "HttpClient" in text and "X-Phone-Engine-Token" in text


def test_the_test_project_holds_no_bluetooth_claim():
    text = "\n".join(path.read_text(encoding="utf-8") for path in TEST_PROJECT.glob("*.cs"))
    # Nothing here may pretend to exercise the radio.
    assert "Windows.Devices.Bluetooth" not in text
    assert "StreamSocket" not in text
    assert "RfcommDeviceService" not in text


def test_the_history_store_and_bridge_accept_an_injected_folder_for_testing():
    history = source("Services/MessageHistoryStore.cs")
    bridge = source("Services/BridgeServer.cs")
    assert "string? dataFolder = null" in history
    assert "string? tokenFolder = null" in bridge
    # The production default must still be the local profile.
    assert "Environment.SpecialFolder.LocalApplicationData" in history
    assert "Environment.SpecialFolder.LocalApplicationData" in bridge
