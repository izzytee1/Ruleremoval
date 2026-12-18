$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Devices.Bluetooth.BluetoothDevice,Windows.Devices.Bluetooth,ContentType=WindowsRuntime]
$null=[Windows.Devices.Enumeration.DeviceInformation,Windows.Devices.Enumeration,ContentType=WindowsRuntime]
$null=[Windows.Devices.Enumeration.DeviceInformationCollection,Windows.Devices.Enumeration,ContentType=WindowsRuntime]
$null=[Windows.Devices.Bluetooth.BluetoothConnectionStatus,Windows.Devices.Bluetooth,ContentType=WindowsRuntime]
$asTask=([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {$_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetGenericArguments().Length -eq 1 -and $_.GetParameters().Length -eq 1})[0]
function Await-DeviceList([string]$selector) {
 $op=[Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($selector)
 $task=$asTask.MakeGenericMethod([Windows.Devices.Enumeration.DeviceInformationCollection]).Invoke($null,@($op))
 if(!$task.Wait(5000)){ throw 'Bluetooth discovery timed out' }
 return $task.Result
}
$paired=Await-DeviceList ([Windows.Devices.Bluetooth.BluetoothDevice]::GetDeviceSelectorFromPairingState($true))
$online=Await-DeviceList ([Windows.Devices.Bluetooth.BluetoothDevice]::GetDeviceSelectorFromConnectionStatus([Windows.Devices.Bluetooth.BluetoothConnectionStatus]::Connected))

$le=[Windows.Devices.Bluetooth.BluetoothLEDevice,Windows.Devices.Bluetooth,ContentType=WindowsRuntime]
$paired = @($paired) + @(Await-DeviceList ($le::GetDeviceSelectorFromPairingState($true)))
$online = @($online) + @(Await-DeviceList ($le::GetDeviceSelectorFromConnectionStatus([Windows.Devices.Bluetooth.BluetoothConnectionStatus]::Connected)))
$rows=@{}
foreach($d in (@($paired)+@($online))) {
 if ($d.Name -notmatch 'iPhone') {continue}
 $id=$d.Id
 if($id -match '([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$'){$id=$Matches[0].ToLowerInvariant().Replace('-',':')}
 $connected=$d.Id -in $online.Id
 if(!$rows.ContainsKey($id) -or $connected) {
    $rows[$id]=[pscustomobject]@{id=$id; name=$d.Name.Trim(); connected=$connected}
 }
}
ConvertTo-Json -InputObject @($rows.Values | Sort-Object -Property @{Expression='connected';Descending=$true},name) -Compress


