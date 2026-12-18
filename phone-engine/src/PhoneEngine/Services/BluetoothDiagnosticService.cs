using PhoneEngine.Models;
using Windows.Devices.Bluetooth;
using Windows.Devices.Bluetooth.Rfcomm;
using Windows.Devices.Enumeration;

namespace PhoneEngine.Services;

public sealed class BluetoothDiagnosticService : IDisposable
{
    private readonly DiagnosticLogger _log;
    private readonly Dictionary<string, DeviceRecord> _devices = new();
    private readonly object _deviceGate = new();
    private bool _disposed;

    public BluetoothDiagnosticService(DiagnosticLogger log)
    {
        _log = log;
    }

    public IReadOnlyList<DeviceRecord> CurrentDevices
    {
        get
        {
            lock (_deviceGate)
            {
                return _devices.Values.OrderBy(d => d.Name).ThenBy(d => d.Id).ToArray();
            }
        }
    }

    public async Task RefreshPairedDevicesAsync(CancellationToken ct)
    {
        ThrowIfDisposed();

        if (!await EnsureBluetoothAdapterAsync(ct))
        {
            lock (_deviceGate) _devices.Clear();
            return;
        }

        _log.Info("Bluetooth", "Refreshing already-paired classic Bluetooth devices.");
        var selector = BluetoothDevice.GetDeviceSelectorFromPairingState(true);
        var devices = await DeviceInformation.FindAllAsync(selector).AsTask(ct);
        var refreshed = new Dictionary<string, DeviceRecord>(StringComparer.OrdinalIgnoreCase);

        if (devices.Count == 0)
        {
            _log.Warn("Bluetooth", "No paired Bluetooth devices returned by Windows.");
        }

        foreach (var info in devices)
        {
            ct.ThrowIfCancellationRequested();
            try
            {
                var record = await BuildRecordAsync(info, ct);
                refreshed[record.Id] = record;
                LogDeviceRecord(record, "paired refresh");
            }
            catch (OperationCanceledException) when (ct.IsCancellationRequested)
            {
                throw;
            }
            catch (Exception ex)
            {
                _log.Error("Bluetooth", $"Device paired refresh failed for {info.Name}: {ex.Message}");
            }
        }

        lock (_deviceGate)
        {
            _devices.Clear();
            foreach (var pair in refreshed) _devices[pair.Key] = pair.Value;
        }

        _log.Info("Bluetooth", $"Paired-device refresh complete. Count={refreshed.Count}.");
    }

    public async Task<RfcommDeviceService?> GetFirstRfcommServiceAsync(
        DeviceRecord record,
        Guid serviceUuid,
        CancellationToken ct,
        BluetoothCacheMode cacheMode = BluetoothCacheMode.Uncached)
    {
        using var device = await OpenBluetoothDeviceAsync(record, ct);
        if (device is null) return null;

        var serviceId = RfcommServiceId.FromUuid(serviceUuid);
        var result = await device.GetRfcommServicesForIdAsync(serviceId, cacheMode).AsTask(ct);
        if (result.Error != BluetoothError.Success)
        {
            LogRfcommError(record, result.Error);
            return null;
        }

        var selected = result.Services.FirstOrDefault();
        foreach (var extra in result.Services.Skip(1))
        {
            extra.Dispose();
        }
        return selected;
    }

    private async Task<DeviceRecord> BuildRecordAsync(DeviceInformation info, CancellationToken ct)
    {
        var properties = new Dictionary<string, object?>();
        foreach (var property in info.Properties)
        {
            properties[property.Key] = property.Value;
        }

        BluetoothDevice? device = null;
        try
        {
            device = await BluetoothDevice.FromIdAsync(info.Id).AsTask(ct);
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested)
        {
            throw;
        }
        catch (Exception ex)
        {
            _log.Warn("Bluetooth", $"BluetoothDevice.FromIdAsync failed for {info.Name}: {ex.Message}");
        }

        using (device)
        {
            var name = string.IsNullOrWhiteSpace(info.Name) ? "Unnamed Bluetooth Device" : info.Name;
            var diPaired = info.Pairing?.IsPaired ?? GetBool(properties, "System.Devices.Aep.IsPaired") ?? false;
            var canPair = info.Pairing?.CanPair ?? GetBool(properties, "System.Devices.Aep.CanPair") ?? false;
            var btPaired = device?.DeviceInformation?.Pairing?.IsPaired;
            var status = device?.ConnectionStatus.ToString() ?? "Unavailable";
            var address = device is null ? GetString(properties, "System.Devices.Aep.DeviceAddress") : FormatBluetoothAddress(device.BluetoothAddress);
            var deviceClass = $"DeviceInformationKind={info.Kind}; InterfaceClassGuid={GetString(properties, "System.Devices.InterfaceClassGuid") ?? "Unknown"}";

            return new DeviceRecord(info.Id, name, diPaired, canPair, status, btPaired, deviceClass, address, properties);
        }
    }

    private async Task<BluetoothDevice?> OpenBluetoothDeviceAsync(DeviceRecord record, CancellationToken ct)
    {
        var device = await BluetoothDevice.FromIdAsync(record.Id).AsTask(ct);
        if (device is null)
        {
            _log.Warn("Bluetooth", "Windows returned no BluetoothDevice. Check pairing/trust state.");
        }

        return device;
    }

    private async Task<bool> EnsureBluetoothAdapterAsync(CancellationToken ct)
    {
        var adapter = await BluetoothAdapter.GetDefaultAsync().AsTask(ct);
        if (adapter is null)
        {
            _log.Error("Bluetooth", "Bluetooth adapter missing or unavailable. Enable Bluetooth or attach an adapter.");
            return false;
        }

        return true;
    }

    private void LogDeviceRecord(DeviceRecord record, string reason)
    {
        _log.Info("Bluetooth", $"Device {reason}: Name={record.Name} | Id={record.Id} | IsPaired={record.IsPaired} | CanPair={record.CanPair} | BT.ConnectionStatus={record.BluetoothConnectionStatus} | BT.Pairing.IsPaired={record.BluetoothDeviceIsPaired?.ToString() ?? "Unknown"} | DeviceClass={record.DeviceClass ?? "Unknown"} | BluetoothAddress={record.BluetoothAddress ?? "Unknown"}");

        foreach (var property in record.Properties.OrderBy(p => p.Key))
        {
            _log.Debug("DeviceProperty", $"{record.Name} | {property.Key} = {FormatPropertyValue(property.Value)}");
        }

        if (record.HasPairingMismatch)
        {
            _log.Warn("Bluetooth", $"Pairing mismatch: Windows Bluetooth shows {record.BluetoothConnectionStatus}/BT paired={record.BluetoothDeviceIsPaired}, but DeviceInformation.IsPaired={record.IsPaired}.");
        }

        if (!record.EffectiveIsPaired)
        {
            _log.Warn("Bluetooth", $"Device not paired: {record.Name}.");
        }

        var present = GetBool(record.Properties, "System.Devices.Aep.IsPresent") ?? GetBool(record.Properties, "System.Devices.IsPresent");
        if (present == true && !record.CanPair && !record.EffectiveIsPaired && record.BluetoothConnectionStatus != "Connected")
        {
            _log.Warn("Bluetooth", $"Device visible but not connectable: {record.Name}.");
        }
    }

    private void LogRfcommError(DeviceRecord record, BluetoothError error)
    {
        if (error == BluetoothError.Success) return;
        var message = error == BluetoothError.DeviceNotConnected
            ? "Device visible but not connectable or not connected."
            : error.ToString();

        _log.Warn("RFCOMM", $"{record.Name}: {message}");
        if (error.ToString().Contains("Access", StringComparison.OrdinalIgnoreCase))
        {
            _log.Warn("RFCOMM", "Services blocked by Windows permissions.");
        }

        if (IsIPhone(record) && record.BluetoothConnectionStatus == "Connected")
        {
            _log.Warn("RFCOMM", "iPhone is connected, but the requested RFCOMM profile is unavailable in the current connection.");
        }
    }

    private static bool IsIPhone(DeviceRecord record)
    {
        return record.Name.Contains("iPhone", StringComparison.OrdinalIgnoreCase);
    }

    private static bool? GetBool(IReadOnlyDictionary<string, object?> properties, string key)
    {
        return properties.TryGetValue(key, out var value) && value is bool boolValue ? boolValue : null;
    }

    private static string? GetString(IReadOnlyDictionary<string, object?> properties, string key)
    {
        return properties.TryGetValue(key, out var value) ? value?.ToString() : null;
    }

    private static string FormatBluetoothAddress(ulong address)
    {
        return string.Join(":", Enumerable.Range(0, 6).Reverse().Select(i => ((address >> (i * 8)) & 0xFF).ToString("X2")));
    }

    private static string FormatPropertyValue(object? value)
    {
        if (value is null) return "<null>";
        if (value is string text) return text;
        if (value is byte[] bytes) return Convert.ToHexString(bytes);
        if (value is System.Collections.IEnumerable items && value is not string)
        {
            var values = new List<string>();
            foreach (var item in items)
            {
                values.Add(item?.ToString() ?? "<null>");
            }
            return string.Join(", ", values);
        }

        return value.ToString() ?? string.Empty;
    }

    private void ThrowIfDisposed()
    {
        if (_disposed) throw new ObjectDisposedException(nameof(BluetoothDiagnosticService));
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
    }
}
