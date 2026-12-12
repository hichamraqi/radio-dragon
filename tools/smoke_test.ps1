param(
    [string]$Label = "build",
    [string]$Bundle = "dist\RadioDragon"
)

# يتأكد أن الحزمة المبنية تفتح فعلاً وتصل إلى شاشتها الأولى، وأنها لا تكتب أي عطل.
$ErrorActionPreference = "Stop"
$exe = Join-Path $Bundle "RadioDragon.exe"
if (-not (Test-Path $exe)) { throw "exe missing: $exe" }

$appdata = Join-Path $env:RUNNER_TEMP ("rdappdata-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $appdata | Out-Null
$env:APPDATA = $appdata
$env:QT_QPA_PLATFORM = "offscreen"

$p = Start-Process -FilePath $exe -PassThru
Start-Sleep -Seconds 25
$alive = -not $p.HasExited
if ($alive) { Stop-Process -Id $p.Id -Force }

$log = Join-Path $appdata "RadioDragon\app.log"
$crash = Join-Path $appdata "RadioDragon\crash.log"
$crashExe = Join-Path $Bundle "RadioDragon-crash.log"

if (Test-Path $crash) { Get-Content $crash -Raw; throw "crash log written during $Label" }
if (Test-Path $crashExe) { Get-Content $crashExe -Raw; throw "crash log next to exe during $Label" }
if (-not (Test-Path $log)) { throw "no log written during $Label" }

$text = Get-Content $log -Raw -Encoding UTF8
if ($text -notmatch "بدأت حلقة الأحداث") { $text; throw "app never reached the main window during $Label" }
if (-not $alive) { $text; throw "app exited before the check during $Label" }

"smoke ok ($Label)"
$text
