param([Parameter(Mandatory=$true)][string]$Installer)
$ErrorActionPreference = "Stop"
$directory = Join-Path $env:RUNNER_TEMP "Bridge install test with spaces"
$programs = [Environment]::GetFolderPath('Programs')
$shortcut = Join-Path $programs 'dpdfnet-mic-bridge.lnk'
$legacy = Join-Path $programs 'DPDFNet Mic Bridge.lnk'
$runtime = Join-Path $directory '_internal'
$personal = Join-Path $directory 'keep.txt'
foreach ($iteration in 1..2) {
    if ($iteration -eq 2) {
        Move-Item $shortcut $legacy
        Rename-Item $metadata[0].FullName 'dpdfnet_mic_bridge-0.0.0.dist-info'
        # Simulate a retired dependency, a stale native library and an older wheel.
        New-Item -ItemType Directory -Path "$runtime\retired\lib", "$runtime\dpdfnet_native-0.0.0.dist-info" | Out-Null
        Set-Content "$runtime\retired\lib\old.dll" 'obsolete'
        Set-Content "$runtime\obsolete.pyd" 'obsolete'
        Set-Content "$runtime\dpdfnet_native-0.0.0.dist-info\METADATA" 'obsolete'
    }
    $taskChoices = Join-Path $env:RUNNER_TEMP "bridge-tasks-$iteration.ini"
    Remove-Item $taskChoices -ErrorAction SilentlyContinue
    $process = Start-Process -FilePath $Installer -ArgumentList @("/SAVEINF=`"$taskChoices`"", '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/DIR=`"$directory`"") -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Installer/upgrade failed: $($process.ExitCode)" }
    if (-not (Test-Path $taskChoices)) { throw "Installer did not save selected tasks for run $iteration" }
    $choices = Get-Content $taskChoices -Raw
    if ($choices -match '(?m)^Tasks=([^\r\n]*)') {
        if ($Matches[1] -match 'installvbcable') { throw "VB-CABLE was selected by default on run $iteration" }
    } else {
        throw "Installer did not record tasks for run $iteration"
    }
    if (-not (Test-Path $shortcut) -or (Test-Path $legacy)) { throw "Start menu shortcut migration failed" }
    $files = Get-ChildItem $runtime -Recurse -Force
    if ($iteration -eq 1) {
        $clean = $files
        Set-Content $personal 'Keep across upgrades'
    } else {
        if ((Get-Content $personal) -ne 'Keep across upgrades') { throw 'Setup changed a file outside the runtime' }
        if (Compare-Object $clean $files -Property FullName, Length) { throw 'Upgraded runtime differs from a clean install' }
        Remove-Item $personal
    }
    $metadata = @(Get-ChildItem $runtime -Directory -Filter 'dpdfnet_mic_bridge-*.dist-info')
    if ($metadata.Count -ne 1 -or $metadata[0].Name -eq 'dpdfnet_mic_bridge-0.0.0.dist-info') {
        throw "Expected only the installed version's package metadata"
    }
    $vendor = Join-Path $directory 'vendor\vbcable'
    foreach ($name in @('VBCABLE_Setup_x64.exe', 'vbMmeCable64_win10.inf', 'vbaudio_cable64_win10.cat', 'readme.txt')) {
        if (-not (Test-Path (Join-Path $vendor $name))) { throw "Bundled VB-CABLE is missing $name" }
    }
    $expected = (Get-Content packaging/vbcable.json -Raw | ConvertFrom-Json).setup_x64_sha256
    $actual = (Get-FileHash (Join-Path $vendor 'VBCABLE_Setup_x64.exe') -Algorithm SHA256).Hash
    if ($actual -ne $expected) { throw 'Bundled VB-CABLE setup hash mismatch' }
    & "$directory\dpdfnet-mic-bridge-cli.exe" --help
    if ($LASTEXITCODE -ne 0) { throw "Installed CLI startup failed" }
    & "$directory\dpdfnet-mic-bridge-cli.exe" _desktop-ui-test
    if ($LASTEXITCODE -ne 0) { throw "Installed desktop smoke test failed" }
    uv run --no-sync python packaging/check_model_smoke.py "$directory\dpdfnet-mic-bridge-cli.exe"
    if ($LASTEXITCODE -ne 0) { throw "Installed model inference failed" }
}
$process = Start-Process -FilePath "$directory\unins000.exe" -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') -Wait -PassThru
if ($process.ExitCode -ne 0) { throw "Uninstall failed: $($process.ExitCode)" }
if (Test-Path $shortcut) { throw 'Installer left a Start menu shortcut behind' }
if (Test-Path $directory) { throw 'Installer left application files behind' }
