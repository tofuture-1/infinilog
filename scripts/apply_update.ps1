$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($env:INFINILOG_UPDATE_ROOT)
$stage = [IO.Path]::GetFullPath($env:INFINILOG_UPDATE_STAGE)
if ([IO.Path]::GetDirectoryName($stage) -ne $root -or
    -not [IO.Path]::GetFileName($stage).StartsWith('.infinilog-update-')) { exit 2 }

$payload = Join-Path $stage 'payload'
$backup = Join-Path $stage 'previous'
$exe = 'INFINILOG.exe'
$runtime = '_internal'
$log = Join-Path $root 'infinilog_update.log'
$lock = $null
$oldExe = $oldRuntime = $newExe = $newRuntime = $false
try {
    $app = Get-Process -Id ([int]$env:INFINILOG_UPDATE_PID) -ErrorAction SilentlyContinue
    if ($app -and -not $app.WaitForExit(120000)) { throw 'INFINILOG did not close in time.' }
    $lock = [IO.File]::Open((Join-Path $root '.infinilog-update.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    $installed = [IO.File]::ReadAllText((Join-Path $root '_internal\version.txt')).Trim()
    if ($installed -ne $env:INFINILOG_UPDATE_VERSION) { throw 'The installed version has changed.' }
    [IO.Directory]::CreateDirectory($backup) | Out-Null
    [IO.File]::Move((Join-Path $root $exe), (Join-Path $backup $exe))
    $oldExe = $true
    [IO.Directory]::Move((Join-Path $root $runtime), (Join-Path $backup $runtime))
    $oldRuntime = $true
    [IO.Directory]::Move((Join-Path $payload $runtime), (Join-Path $root $runtime))
    $newRuntime = $true
    [IO.File]::Move((Join-Path $payload $exe), (Join-Path $root $exe))
    $newExe = $true
    $configArg = '"' + $env:INFINILOG_UPDATE_CONFIG + '"'
    Start-Process -FilePath (Join-Path $root $exe) -ArgumentList '--config', $configArg -WorkingDirectory $root
}
catch {
    $failure = $_.Exception.Message
    try {
        if ($newExe) { [IO.File]::Move((Join-Path $root $exe), (Join-Path $payload $exe)) }
        if ($newRuntime) { [IO.Directory]::Move((Join-Path $root $runtime), (Join-Path $payload $runtime)) }
        if ($oldRuntime) { [IO.Directory]::Move((Join-Path $backup $runtime), (Join-Path $root $runtime)) }
        if ($oldExe) { [IO.File]::Move((Join-Path $backup $exe), (Join-Path $root $exe)) }
    }
    catch { $failure += " Rollback error: $($_.Exception.Message)" }
    Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) $failure"
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show("$failure`n`n$log", 'INFINILOG Update')
    exit 1
}
finally {
    if ($lock) { $lock.Dispose() }
}
Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) Update installed. Previous files: $backup"
