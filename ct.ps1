# Chosen-text pagefile study: guest-side script (Windows 11 lab guest).
# Copyright (c) 2026 Lucid Truth Technologies. MIT License (see LICENSE).
#
# Fetched from the host kit server and run elevated through the Run dialog:
#   powershell -ep bypass -c iwr http://192.168.122.1:6969/kit/ct.ps1 -o C:\ct.ps1;C:\ct.ps1 plant
#
# plant: reports the Windows build and the memory compression state ("ctinfo"), streams kit/blob.bin
#   from the host straight into one committed private region (never to a file; one small reused
#   buffer, zeroed afterward), reports SHA-256 of every 64th page read back from that region plus the
#   region's base address ("planted"), empties this process's working set, then stays alive holding
#   the region until the host publishes kit/ctstop or 3 hours pass ("ctdone").
# hog [HOLD]: memory pressure, run as a separate process while plant holds its region. Allocates
#   64 MiB blocks of xorshift (incompressible) data until available memory falls below 150 MB
#   (or 400 blocks), holds HOLD seconds (default 90), frees everything and reports "hog".
# mcoff: turns memory compression off (takes effect after a restart) and reports "mcoff".
#
# chrome: installs Chrome from kit/chrome.msi and reports its version ("chrome"); used by the
#   browser demonstration in demo/.
# noexpire: sets the signed-in lab user's password to never expire and reports ("noexpire"), so
#   that the guest's automatic sign-in still works after a restart. info: reports "ctinfo" only.
# arm [HOLD]: the compression-off control. Turns memory compression off, registers a startup task
#   that runs "auto HOLD" as SYSTEM, reports "armed" and restarts the guest. No sign-in is needed
#   after the restart.
# auto [HOLD]: run by that task at boot: waits for the host, plants as above, then starts
#   C:\ct.ps1 hog HOLD as its own process and holds the region. The task removes itself first.

param([string]$Action = "plant", [string]$Arg = "")
$ErrorActionPreference = "Continue"
$H = "http://192.168.122.1:6969"

function Report($step, $data) {
    try {
        $body = @{ step = $step; utc = (Get-Date).ToUniversalTime().ToString("o"); host = $env:COMPUTERNAME; data = $data } |
            ConvertTo-Json -Depth 8 -Compress
    } catch { $body = (@{ step = $step; convert_error = "$_" } | ConvertTo-Json -Compress) }
    try { Invoke-RestMethod -Uri "$H/collect" -Method Post -Body ([Text.Encoding]::UTF8.GetBytes($body)) -ContentType "application/json; charset=utf-8" -TimeoutSec 60 | Out-Null }
    catch { }
}

function Info {
    $cv = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion"
    $os = Get-CimInstance Win32_OperatingSystem
    $mm = Get-MMAgent
    $pf = @(Get-CimInstance Win32_PageFileUsage | ForEach-Object { @{ name = $_.Name; allocated_mb = $_.AllocatedBaseSize; current_mb = $_.CurrentUsage; peak_mb = $_.PeakUsage } })
    return @{ build = $cv.CurrentBuild; ubr = $cv.UBR; display_version = $cv.DisplayVersion; product = $cv.ProductName;
              total_mb = [math]::Round($os.TotalVisibleMemorySize / 1KB); free_mb = [math]::Round($os.FreePhysicalMemory / 1KB);
              memory_compression = $mm.MemoryCompression; page_combining = $mm.PageCombining; pagefile = $pf;
              ps_version = "$($PSVersionTable.PSVersion)"; pid = $PID }
}

switch ($Action) {
    "noexpire" {
        # Run before any restart. The lab guest signs in automatically at boot, but only while the
        # lab user's password has not expired; the default limit is 42 days, and on an older image a
        # restart ends at "Your password has expired and must be changed". This changes nothing but
        # the expiry flag of the signed-in user, inside the run's overlay.
        $ok = $true; $err = ""
        try { Set-LocalUser -Name $env:USERNAME -PasswordNeverExpires $true -ErrorAction Stop } catch { $ok = $false; $err = "$_" }
        $u = Get-LocalUser -Name $env:USERNAME | Select-Object Name, Enabled, PasswordLastSet, PasswordExpires
        $wl = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
        Report "noexpire" @{ ok = $ok; error = $err; user = "$($u.Name)"; password_last_set = "$($u.PasswordLastSet)"; password_expires = "$($u.PasswordExpires)";
                             auto_admin_logon = "$($wl.AutoAdminLogon)"; default_user = "$($wl.DefaultUserName)" }
    }
    "arm" {
        # Compression-off control without a sign-in after the reboot (for a guest that stops at
        # the sign-in screen; nothing here types a credential): turn memory compression off,
        # register a startup task that runs "auto" as SYSTEM, report, restart.
        Disable-MMAgent -MemoryCompression
        $hold = if ($Arg) { [int]$Arg } else { 180 }
        $act = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-ep bypass -f C:\ct.ps1 auto $hold"
        $trg = New-ScheduledTaskTrigger -AtStartup
        $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 4)
        $ok = $true; $err = ""
        try { Register-ScheduledTask -TaskName "PfcarveCtAuto" -Action $act -Trigger $trg -Settings $set -User "SYSTEM" -RunLevel Highest -Force -ErrorAction Stop | Out-Null }
        catch { $ok = $false; $err = "$_" }
        Report "armed" @{ ok = $ok; error = $err; mm = (Get-MMAgent | Select-Object MemoryCompression, PageCombining); info = (Info) }
        if ($ok) { shutdown.exe /r /t 5 }
    }
    { $_ -in "plant", "auto" } {
        if ($Action -eq "auto") {
            # started at boot: wait until the host answers (up to 10 minutes), and never run twice
            Unregister-ScheduledTask -TaskName "PfcarveCtAuto" -Confirm:$false -ErrorAction SilentlyContinue
            for ($i = 0; $i -lt 120; $i++) {
                try { if ((Invoke-WebRequest -UseBasicParsing -Uri "$H/status" -TimeoutSec 5).StatusCode -eq 200) { break } } catch { }
                Start-Sleep 5
            }
        }
        Report "ctinfo" (Info)
        Add-Type -TypeDefinition @"
using System; using System.IO; using System.Net; using System.Runtime.InteropServices; using System.Security.Cryptography; using System.Text;
public static class CtPlant {
  [DllImport("kernel32.dll")] static extern IntPtr VirtualAlloc(IntPtr a, UIntPtr s, uint t, uint p);
  [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
  [DllImport("psapi.dll")] static extern bool EmptyWorkingSet(IntPtr h);
  public static IntPtr Base = IntPtr.Zero; public static long Length = 0;
  public static string Plant(string url) {
    HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url); req.Timeout = 600000; req.ReadWriteTimeout = 600000;
    using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse()) {
      long len = resp.ContentLength; if (len <= 0 || (len % 4096) != 0) return "{\"ok\":false,\"error\":\"bad length " + len + "\"}";
      IntPtr p = VirtualAlloc(IntPtr.Zero, (UIntPtr)(ulong)len, 0x3000, 4); if (p == IntPtr.Zero) return "{\"ok\":false,\"error\":\"VirtualAlloc failed\"}";
      byte[] buf = new byte[65536]; long off = 0;
      using (Stream s = resp.GetResponseStream()) {
        while (off < len) { int n = s.Read(buf, 0, (int)Math.Min((long)buf.Length, len - off)); if (n <= 0) break; Marshal.Copy(buf, 0, new IntPtr(p.ToInt64() + off), n); off += n; }
      }
      Array.Clear(buf, 0, buf.Length);
      if (off != len) return "{\"ok\":false,\"error\":\"short read " + off + " of " + len + "\"}";
      Base = p; Length = len;
      StringBuilder sb = new StringBuilder(); byte[] page = new byte[4096]; int count = 0;
      using (SHA256 sha = SHA256.Create()) {
        for (long i = 0; i * 4096 < len; i += 64) {
          Marshal.Copy(new IntPtr(p.ToInt64() + i * 4096), page, 0, 4096); byte[] d = sha.ComputeHash(page);
          if (count > 0) sb.Append(","); sb.Append("\"").Append(i).Append("\":\"").Append(BitConverter.ToString(d).Replace("-", "").ToLower()).Append("\""); count++;
        }
      }
      Array.Clear(page, 0, page.Length);
      return "{\"ok\":true,\"base\":\"0x" + p.ToInt64().ToString("x") + "\",\"length\":" + len + ",\"sampled\":" + count + ",\"hashes\":{" + sb.ToString() + "}}";
    }
  }
  public static bool Trim() { return EmptyWorkingSet(GetCurrentProcess()); }
}
"@
        $t0 = Get-Date
        try { $r = [CtPlant]::Plant("$H/kit/blob.bin") | ConvertFrom-Json } catch { $r = @{ ok = $false; error = "$_" } }
        $secs = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
        [GC]::Collect()
        $trim = $false
        if ($r.ok) { $trim = [CtPlant]::Trim() }
        Report "planted" @{ result = $r; plant_seconds = $secs; working_set_emptied = $trim; info = (Info); action = $Action; user = "$env:USERNAME" }
        if ($r.ok -and $Action -eq "auto") {
            # no one is signed in to start the hog: start it from here, as its own process
            Start-Sleep 30
            $hold = if ($Arg) { [int]$Arg } else { 180 }
            Start-Process powershell.exe -ArgumentList "-ep", "bypass", "-f", "C:\ct.ps1", "hog", "$hold" -WindowStyle Hidden
        }
        if ($r.ok) {
            $why = "timeout"
            for ($i = 0; $i -lt 720; $i++) {
                Start-Sleep 15
                try {
                    $resp = Invoke-WebRequest -UseBasicParsing -Uri "$H/kit/ctstop" -TimeoutSec 5
                    if ($resp.StatusCode -eq 200) { $why = "ctstop"; break }
                } catch { }
            }
            Report "ctdone" @{ released_by = $why; info = (Info) }
        }
    }
    "info" { Report "ctinfo" (Info) }
    "chrome" {
        # Browser demonstration: install Chrome from kit/chrome.msi (the enterprise MSI) and report
        # the installed version. Runs elevated, inside the run's own disk overlay.
        $ok = $true; $err = ""; $exe = "C:\Program Files\Google\Chrome\Application\chrome.exe"
        $ProgressPreference = "SilentlyContinue"  # Windows PowerShell's progress bar slows a large download several times over
        try {
            Invoke-WebRequest -UseBasicParsing -Uri "$H/kit/chrome.msi" -OutFile "C:\chrome.msi" -ErrorAction Stop
            $p = Start-Process msiexec.exe -ArgumentList "/i", "C:\chrome.msi", "/qn", "/norestart" -Wait -PassThru
            if ($p.ExitCode -ne 0) { $ok = $false; $err = "msiexec exit $($p.ExitCode)" }
        } catch { $ok = $false; $err = "$_" }
        Remove-Item "C:\chrome.msi" -ErrorAction SilentlyContinue
        $ver = if (Test-Path $exe) { (Get-Item $exe).VersionInfo.ProductVersion } else { "" }
        if (-not $ver) { $ok = $false }
        Report "chrome" @{ ok = $ok; error = $err; version = "$ver"; info = (Info) }
    }
    "hog" {
        $hold = if ($Arg) { [int]$Arg } else { 90 }
        $before = Info
        Add-Type -TypeDefinition @"
using System; using System.Collections.Generic; using System.Runtime.InteropServices;
public static class Hog {
  [DllImport("kernel32.dll")] static extern IntPtr VirtualAlloc(IntPtr a, UIntPtr s, uint t, uint p);
  [DllImport("kernel32.dll")] static extern bool VirtualFree(IntPtr a, UIntPtr s, uint t);
  [StructLayout(LayoutKind.Sequential)] public class MS { public uint len = 64; public uint load; public ulong tp, ap, tf, af, tv, av, ae; }
  [DllImport("kernel32.dll")] static extern bool GlobalMemoryStatusEx([In, Out] MS m);
  public static string Run(ulong floorMb, int holdSec) {
    var blocks = new List<IntPtr>(); ulong chunk = 64UL << 20; ulong x = 0x9E3779B97F4A7C15UL; var m = new MS(); ulong minAvail = ulong.MaxValue;
    var t0 = DateTime.UtcNow;
    while (true) {
      GlobalMemoryStatusEx(m); ulong avail = m.ap >> 20; if (avail < minAvail) minAvail = avail;
      if (avail < floorMb || blocks.Count >= 400) break;
      IntPtr p = VirtualAlloc(IntPtr.Zero, (UIntPtr)chunk, 0x3000, 4); if (p == IntPtr.Zero) break;
      for (long o = 0; o < (long)chunk; o += 8) { x ^= x << 13; x ^= x >> 7; x ^= x << 17; Marshal.WriteInt64(p, (int)o, (long)x); }
      blocks.Add(p);
    }
    var filled = DateTime.UtcNow;
    for (int i = 0; i < holdSec; i++) { System.Threading.Thread.Sleep(1000); GlobalMemoryStatusEx(m); if ((m.ap >> 20) < minAvail) minAvail = m.ap >> 20; }
    foreach (var p in blocks) VirtualFree(p, UIntPtr.Zero, 0x8000);
    return String.Format("{{\"chunks_64mb\":{0},\"min_avail_mb\":{1},\"fill_seconds\":{2:F1},\"hold_seconds\":{3}}}", blocks.Count, minAvail, (filled - t0).TotalSeconds, holdSec);
  }
}
"@
        $r = [Hog]::Run(150, $hold) | ConvertFrom-Json
        Start-Sleep 5
        Report "hog" @{ result = $r; before = $before; after = (Info) }
    }
    "mcoff" {
        Disable-MMAgent -MemoryCompression
        Report "mcoff" @{ mm = (Get-MMAgent | Select-Object MemoryCompression, PageCombining) }
    }
    default { Report "unknown" @{ action = $Action } }
}
