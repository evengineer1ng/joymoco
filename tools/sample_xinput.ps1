Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class XInputProbe {
  [StructLayout(LayoutKind.Sequential)] public struct Pad { public ushort Buttons; public byte LT, RT; public short LX, LY, RX, RY; }
  [StructLayout(LayoutKind.Sequential)] public struct State { public uint Packet; public Pad Gamepad; }
  [DllImport("xinput1_4.dll")] public static extern uint XInputGetState(uint index, out State state);
}
'@
$stats = 0..3 | ForEach-Object { [ordered]@{slot=$_; seen=$false; ltMin=255; ltMax=0; rtMin=255; rtMax=0; lxMin=32767; lxMax=-32768; packets=0} }
$until = [DateTime]::UtcNow.AddSeconds(8)
while ([DateTime]::UtcNow -lt $until) {
  foreach ($item in $stats) {
    $state = New-Object XInputProbe+State
    if ([XInputProbe]::XInputGetState($item.slot, [ref]$state) -eq 0) {
      $item.seen=$true; $item.packets++
      $item.ltMin=[Math]::Min($item.ltMin,$state.Gamepad.LT); $item.ltMax=[Math]::Max($item.ltMax,$state.Gamepad.LT)
      $item.rtMin=[Math]::Min($item.rtMin,$state.Gamepad.RT); $item.rtMax=[Math]::Max($item.rtMax,$state.Gamepad.RT)
      $item.lxMin=[Math]::Min($item.lxMin,$state.Gamepad.LX); $item.lxMax=[Math]::Max($item.lxMax,$state.Gamepad.LX)
    }
  }
  Start-Sleep -Milliseconds 10
}
$stats | ForEach-Object { [pscustomobject]$_ } | Format-Table -AutoSize
