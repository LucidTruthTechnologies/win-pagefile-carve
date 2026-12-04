# Chosen-text pagefile study: guest-side planter (Windows 11 lab guest). 2026-12-04.
#
# Fetched from the host kit server and run elevated through the Run dialog:
#   powershell -ep bypass -c iwr http://192.168.122.1:6969/kit/ct.ps1 -o C:\ct.ps1;C:\ct.ps1 plant
#
# plant: reports the Windows build and the memory compression state ("ctinfo"), streams kit/blob.bin
#   from the host straight into one committed private region (never to a file; one small reused
#   buffer, zeroed afterward), reports SHA-256 of every 64th page read back from that region plus the
#   region's base address ("planted"), empties this process's working set, then stays alive holding
#   the region until the host publishes kit/ctstop or 3 hours pass ("ctdone").
# Memory pressure is applied separately by a memory-hog script (go.ps1, not in this repository).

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
    "plant" {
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
        Report "planted" @{ result = $r; plant_seconds = $secs; working_set_emptied = $trim; info = (Info) }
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
    default { Report "unknown" @{ action = $Action } }
}
