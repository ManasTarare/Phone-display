# PC Monitor: checks why a phone can't connect over Wi-Fi. Changes nothing unless started with -Fix.
# -Fix (used by "Allow Wi-Fi (firewall).bat", needs administrator) opens the PC Monitor ports to the local network.
param([switch]$Fix)
$ports = 8765, 18765, 28765   # same list as PORTS in server.py
$ruleName = 'PC Monitor (local network)'
$script:problems = 0

function Say-Ok($t)   { Write-Host "  [ OK ] $t" -ForegroundColor Green }
function Say-Bad($t, $todo) { $script:problems++; Write-Host "  [FIX ] $t" -ForegroundColor Yellow; if ($todo) { Write-Host "         -> $todo" } }
function Say-Info($t) { Write-Host "  [INFO] $t" }

# Clicking "Cancel" on Windows' "allow Python?" popup makes Block rules, and Block always beats Allow.
function Get-PythonBlock {
  Get-NetFirewallRule -Direction Inbound -Action Block -Enabled True -ErrorAction SilentlyContinue | Where-Object {
    ($_ | Get-NetFirewallApplicationFilter).Program -match '\\pythonw?[\d.]*\.exe$' }
}

# The reply of a PC Monitor on this port, or $null
function Get-Hello($port) {
  $r = $null
  try {
    $q = [Net.WebRequest]::Create("http://127.0.0.1:$port/hello"); $q.Timeout = 1500; $q.Proxy = $null
    try { $r = $q.GetResponse() } catch [Net.WebException] { $r = $_.Exception.Response }
    if (-not $r) { return $null }
    $text = (New-Object IO.StreamReader($r.GetResponseStream())).ReadToEnd()
    if ($text -match '"name"') { return $text }
  } catch { } finally { if ($r) { $r.Close() } }
  return $null
}

if ($Fix) {
  try {
    $old = 'PC Monitor (port 8765, local network)', $ruleName
    Get-NetFirewallRule -DisplayName $old -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction Stop
    New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort $ports `
      -RemoteAddress LocalSubnet -Profile Any -ErrorAction Stop | Out-Null
    Write-Host 'Firewall rule added.' -ForegroundColor Green
  } catch { Write-Host "Could not add the rule: $_" -ForegroundColor Red }
  $blocked = @(Get-PythonBlock)
  if ($blocked.Count) {
    Write-Host ''
    Write-Host "Windows has $($blocked.Count) rule(s) that block Python from the network. They also block PC Monitor."
    $blocked | ForEach-Object { Write-Host "  - $($_.DisplayName)" }
    Write-Host 'If you turn them off, other Python programs can be reached only where another rule allows it.'
    if ((Read-Host 'Turn these blocking rules off? (Y/N)') -match '^\s*y') {
      try { $blocked | Disable-NetFirewallRule -ErrorAction Stop; Write-Host 'Turned off.' -ForegroundColor Green }
      catch { Write-Host "Could not turn them off: $_" -ForegroundColor Red }
    } else { Write-Host 'Left on. The phone will probably not connect over Wi-Fi.' }
  }
  return
}

Write-Host ''
Write-Host '  PC Monitor connection check'
Write-Host '  ------------------------------------------'

# 1. Python
$py = & cmd /c 'python -c "import sys; print(sys.version.split()[0])" 2>nul'
if ($py) { Say-Ok "Python $py" } else { Say-Bad 'Python is not installed (or only the Microsoft Store shortcut is).' 'Install it from python.org and tick "Add python.exe to PATH".' }

# 2. Is this the fixed version?
$code = Get-Content "$PSScriptRoot\server.py" -Raw -ErrorAction SilentlyContinue
if ($code -match '\[8765, 18765, 28765\]') { Say-Ok 'This folder has the version with spare ports' } else { Say-Bad 'This folder has an old or changed server.py.' 'Download PC Monitor again.' }

# 3. Is it running, and on which port?
$live = $ports | Where-Object { Get-Hello $_ } | Select-Object -First 1
if ($live) {
  Say-Ok "PC Monitor is running on port $live"
  $local = Get-NetTCPConnection -State Listen -LocalPort $live -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($local.LocalAddress -eq '127.0.0.1') { Say-Bad 'It was started in USB-only mode, so Wi-Fi is off.' 'Close it and run "Start PC Monitor.bat".' }
  if ($live -ne 8765) { Say-Info "Port 8765 is not available here, so the phone needs app 1.2.1 or newer." }
} else { Say-Bad 'PC Monitor is not running.' 'Run "Start PC Monitor.bat", leave it open, then run this check again.' }
$reserved = & netsh int ipv4 show excludedportrange protocol=tcp | ForEach-Object {
  if ($_ -match '^\s*(\d+)\s+(\d+)') { $a = [int]$matches[1]; $b = [int]$matches[2]; $ports | Where-Object { $_ -ge $a -and $_ -le $b } } }
if ($reserved) { Say-Info "Windows has reserved port $(@($reserved | Select-Object -Unique) -join ', ') for itself." }

# 4. Networks
$nets = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue)
$ips = @(Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' })
if ($ips.Count) { $ips | ForEach-Object { Say-Info "Network: $($_.InterfaceAlias) = $($_.IPAddress)" } } else { Say-Bad 'This PC is not on any network.' 'Connect it to the same Wi-Fi or router as the phone.' }
$vpn = @(Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object { $_.Status -eq 'Up' -and $_.InterfaceDescription -match 'VPN|TAP-|Wintun|WireGuard|Tunnel|Nord|Proton|WARP|AnyConnect|Fortinet' })
if ($vpn.Count) { Say-Info "A VPN looks active ($($vpn[0].Name)). If the phone can't connect, turn it off and try again." }

# 5. Firewall
$rule = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -eq 'True' } | Select-Object -First 1
$open = if ($rule) { @(($rule | Get-NetFirewallPortFilter).LocalPort) } else { @() }
if (-not (@($ports | Where-Object { $open -notcontains "$_" }).Count)) { Say-Ok 'Windows Firewall lets the phone in' } else { Say-Bad 'The Windows Firewall rule is missing or from an older version.' 'Run "Allow Wi-Fi (firewall).bat" and click Yes.' }
if (@(Get-PythonBlock).Count) { Say-Bad 'Windows Firewall has rules that block Python.' 'Run "Allow Wi-Fi (firewall).bat" and answer Y when it asks about them.' }
$active = $nets | ForEach-Object { if ("$($_.NetworkCategory)" -eq 'DomainAuthenticated') { 'Domain' } else { "$($_.NetworkCategory)" } } | Select-Object -Unique
foreach ($p in $active) {
  if ("$((Get-NetFirewallProfile -Name $p -PolicyStore ActiveStore -ErrorAction SilentlyContinue).AllowInboundRules)" -eq 'False') {
    Say-Bad "Windows blocks ALL incoming connections on $p networks." 'Windows Security > Firewall & network protection > open that network > untick "Blocks all incoming connections".' }
}
$other = @(Get-CimInstance -Namespace root/SecurityCenter2 -ClassName FirewallProduct -ErrorAction SilentlyContinue | ForEach-Object displayName | Select-Object -Unique)
if ($other.Count) { Say-Info "Another firewall is installed: $($other -join ', '). It may need to allow Python too." }

Write-Host ''
if ($script:problems) { Write-Host "  $($script:problems) thing(s) to fix. Do the steps marked with ->, then run this check again." -ForegroundColor Yellow }
else {
  Write-Host '  This PC looks fine. Last test, in the browser on the phone, open:' -ForegroundColor Green
  $ips | ForEach-Object { Write-Host "    http://$($_.IPAddress):$live/hello" }
  Write-Host '  - A short text with this PC''s name: the network works. Install the newest phone app.'
  Write-Host '  - Nothing loads on any of them: the router keeps devices apart (guest Wi-Fi does this). Use the normal Wi-Fi or a hotspot.'
}
Write-Host ''
