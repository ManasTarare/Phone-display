# Builds PC-Monitor.apk without Android Studio, using only the SDK command-line tools.
# Usage: powershell -ExecutionPolicy Bypass -File build.ps1   (from this folder)
$ErrorActionPreference = 'Stop'
$here  = $PSScriptRoot
$sdk   = 'C:\Users\manas\Android\Sdk'
$bt    = "$sdk\build-tools\34.0.0"
$jar   = "$sdk\platforms\android-27\android.jar"
$env:JAVA_HOME = (Get-ChildItem 'C:\Program Files\Microsoft' -Directory | Where-Object Name -like 'jdk-17*' | Select-Object -First 1).FullName
$env:Path = "$env:JAVA_HOME\bin;$env:Path"
$out   = "$here\build"

if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force "$out\gen\com\home\pcmonitor", "$out\classes", "$out\dex" | Out-Null

# The secret key from the PC server is built into the app, so only this app can read the stats.
$key = (Get-Content "$here\..\key.txt" -Raw).Trim()
@"
package com.home.pcmonitor;
final class Config { static final String KEY = "$key"; }
"@ | Set-Content -Encoding ascii "$out\gen\com\home\pcmonitor\Config.java"

Write-Host '1/5 resources'
& "$bt\aapt2.exe" compile --dir "$here\res" -o "$out\res.zip"
if ($LASTEXITCODE) { throw 'aapt2 compile failed' }
& "$bt\aapt2.exe" link -o "$out\unsigned.apk" -I $jar --manifest "$here\AndroidManifest.xml" -A "$here\assets" "$out\res.zip"
if ($LASTEXITCODE) { throw 'aapt2 link failed' }

Write-Host '2/5 java'
$src = @(Get-ChildItem "$here\src", "$out\gen" -Recurse -Filter *.java | ForEach-Object FullName)
& javac -nowarn -source 8 -target 8 -bootclasspath $jar -d "$out\classes" @src 2>&1 | Where-Object { $_ -notmatch 'warning|^\d+ warning' }
if ($LASTEXITCODE) { throw 'javac failed' }

Write-Host '3/5 dex'
$classes = @(Get-ChildItem "$out\classes" -Recurse -Filter *.class | ForEach-Object FullName)
& "$bt\d8.bat" --release --min-api 26 --lib $jar --output "$out\dex" @classes
if ($LASTEXITCODE) { throw 'd8 failed' }

Write-Host '4/5 package'
python -c "import zipfile,sys; z=zipfile.ZipFile(sys.argv[1],'a'); z.write(sys.argv[2],'classes.dex'); z.close()" "$out\unsigned.apk" "$out\dex\classes.dex"
& "$bt\zipalign.exe" -f -p 4 "$out\unsigned.apk" "$out\aligned.apk"
if ($LASTEXITCODE) { throw 'zipalign failed' }

Write-Host '5/5 sign'
$ks = "$here\pcmonitor.keystore"
if (-not (Test-Path $ks)) {
  $ErrorActionPreference = 'Continue'   # keytool prints progress on stderr
  & keytool -genkeypair -keystore $ks -storepass pcmonitor -keypass pcmonitor -alias pcmonitor `
    -keyalg RSA -keysize 2048 -validity 10000 -dname 'CN=PC Monitor' 2>&1 | Out-Null
}
& "$bt\apksigner.bat" sign --ks $ks --ks-pass pass:pcmonitor --key-pass pass:pcmonitor --out "$here\..\PC-Monitor.apk" "$out\aligned.apk"
if ($LASTEXITCODE) { throw 'apksigner failed' }
Write-Host "Built: $(Resolve-Path "$here\..\PC-Monitor.apk")"
