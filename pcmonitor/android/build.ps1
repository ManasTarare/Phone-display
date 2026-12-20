# Builds PC-Monitor.apk without Android Studio, using only the Android SDK command-line tools.
#
# Needs: JDK 17 (e.g. `winget install Microsoft.OpenJDK.17`) and an Android SDK with
#        "build-tools;34.0.0" and "platforms;android-27" (see README).
# Usage: powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot

function Find-First($paths) { foreach ($p in $paths) { if ($p -and (Test-Path $p)) { return (Resolve-Path $p).Path } } return $null }

$sdk = Find-First @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT, "$env:LOCALAPPDATA\Android\Sdk", "$env:USERPROFILE\Android\Sdk")
if (-not $sdk) { throw 'Android SDK not found. Set ANDROID_HOME to your SDK folder.' }
$bt = Find-First @("$sdk\build-tools\34.0.0") ; if (-not $bt) { $bt = (Get-ChildItem "$sdk\build-tools" -Directory | Sort-Object Name -Descending | Select-Object -First 1).FullName }
$jar = Find-First @("$sdk\platforms\android-27\android.jar")
if (-not $bt -or -not $jar) { throw 'Install with: sdkmanager "build-tools;34.0.0" "platforms;android-27"' }

if (-not $env:JAVA_HOME -or -not (Test-Path "$env:JAVA_HOME\bin\javac.exe")) {
  $jdk = Get-ChildItem 'C:\Program Files\Microsoft', 'C:\Program Files\Java', 'C:\Program Files\Eclipse Adoptium' -Directory -ErrorAction SilentlyContinue |
         Where-Object { Test-Path "$($_.FullName)\bin\javac.exe" } | Select-Object -First 1
  if (-not $jdk) { throw 'JDK not found. Install one: winget install Microsoft.OpenJDK.17' }
  $env:JAVA_HOME = $jdk.FullName
}
$env:Path = "$env:JAVA_HOME\bin;$env:Path"
Write-Host "SDK: $sdk`nJDK: $env:JAVA_HOME"

$out = "$here\build"
if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force "$out\classes", "$out\dex" | Out-Null

Write-Host '1/5 resources'
& "$bt\aapt2.exe" compile --dir "$here\res" -o "$out\res.zip"
if ($LASTEXITCODE) { throw 'aapt2 compile failed' }
& "$bt\aapt2.exe" link -o "$out\unsigned.apk" -I $jar --manifest "$here\AndroidManifest.xml" -A "$here\assets" "$out\res.zip"
if ($LASTEXITCODE) { throw 'aapt2 link failed' }

Write-Host '2/5 java'
$src = @(Get-ChildItem "$here\src" -Recurse -Filter *.java | ForEach-Object FullName)
& javac -nowarn -Xlint:-options -source 8 -target 8 -bootclasspath $jar -d "$out\classes" @src
if ($LASTEXITCODE) { throw 'javac failed' }

Write-Host '3/5 dex'
$classes = @(Get-ChildItem "$out\classes" -Recurse -Filter *.class | ForEach-Object FullName)
& "$bt\d8.bat" --release --min-api 26 --lib $jar --output "$out\dex" @classes
if ($LASTEXITCODE) { throw 'd8 failed' }

Write-Host '4/5 package'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::Open("$out\unsigned.apk", 'Update')
[void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, "$out\dex\classes.dex", 'classes.dex')
$zip.Dispose()
& "$bt\zipalign.exe" -f -p 4 "$out\unsigned.apk" "$out\aligned.apk"
if ($LASTEXITCODE) { throw 'zipalign failed' }

Write-Host '5/5 sign'
# Your own signing key, made on first build and kept out of git. Keep it to install updates over the old app.
$ks = "$here\pcmonitor.keystore"
if (-not (Test-Path $ks)) {
  $ErrorActionPreference = 'Continue'   # keytool prints progress on stderr
  & keytool -genkeypair -keystore $ks -storepass pcmonitor -keypass pcmonitor -alias pcmonitor `
    -keyalg RSA -keysize 2048 -validity 10000 -dname 'CN=PC Monitor' 2>&1 | Out-Null
  $ErrorActionPreference = 'Stop'
}
& "$bt\apksigner.bat" sign --ks $ks --ks-pass pass:pcmonitor --key-pass pass:pcmonitor --out "$here\..\PC-Monitor.apk" "$out\aligned.apk"
if ($LASTEXITCODE) { throw 'apksigner failed' }
Remove-Item "$here\..\PC-Monitor.apk.idsig" -ErrorAction SilentlyContinue
Write-Host "Built: $(Resolve-Path "$here\..\PC-Monitor.apk")"
