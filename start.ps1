# Windows PowerShell 5.1 and PowerShell 7 on Windows; no Python/uv prerequisite.
# Examples: .\start.ps1 service install --workspace-id UUID --principal-id UUID --provider-policy providers.json
#           .\start.ps1 service status; .\start.ps1 credentials api-show
$PotbotOriginalArguments = @($args)
$ErrorActionPreference = 'Stop'
$PotbotRoot = [System.IO.Path]::GetFullPath($PSScriptRoot)
$PotbotUvVersion = '0.12.23'
$PotbotUvDirectory = Join-Path $PotbotRoot '.potbot\runtime\uv'
$PotbotUv = $null
$PotbotTemporaryRoot = $null
$PotbotStartMutex = $null
$PotbotOwnsStartMutex = $false
$PotbotStopEvent = $null
$PotbotRuntimeEvent = $null

function Write-PotbotProgress([string] $Message) {
    [Console]::Error.WriteLine('[Potbot startup] ' + $Message)
}

function ConvertTo-PotbotNativeArgument([AllowEmptyString()][string] $Value) {
    # Windows CommandLineToArgvW/C-runtime escaping. This also preserves empty
    # arguments and literal quotes under Windows PowerShell 5.1's legacy mode.
    $Escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $Escaped = [regex]::Replace($Escaped, '(\\+)$', '$1$1')
    return '"' + $Escaped + '"'
}

function Invoke-PotbotProcess([string] $Executable, [string[]] $Arguments, [switch] $CaptureOutput) {
    if ($PotbotStopEvent -and $PotbotStopEvent.WaitOne(0)) {
        throw [System.OperationCanceledException]::new('Potbot startup was cancelled by stop.bat.')
    }
    $Info = New-Object System.Diagnostics.ProcessStartInfo
    $Info.FileName = $Executable
    $Info.Arguments = (($Arguments | ForEach-Object { ConvertTo-PotbotNativeArgument $_ }) -join ' ')
    $Info.UseShellExecute = $false
    foreach ($Name in @('TEMP', 'TMP', 'TMPDIR', 'POTBOT_TEMP_ROOT')) {
        $Info.EnvironmentVariables[$Name] = $PotbotTemporaryRoot
    }
    # Preserve console input for keyring onboarding. Capture only interpreter discovery.
    $Info.RedirectStandardInput = $false
    $Info.RedirectStandardOutput = $CaptureOutput.IsPresent
    if ($CaptureOutput) { $Info.StandardOutputEncoding = [Text.Encoding]::UTF8 }
    $Info.RedirectStandardError = $false
    $Process = [System.Diagnostics.Process]::Start($Info)
    try {
        if ($CaptureOutput) {
            $Output = $Process.StandardOutput.ReadToEnd().Trim()
            $Process.WaitForExit()
            return @{ Code = $Process.ExitCode; Output = $Output }
        }
        $Process.WaitForExit()
        return $Process.ExitCode
    }
    finally { $Process.Dispose() }
}

function Test-PotbotUv([string] $Candidate) {
    if (-not (Test-Path -LiteralPath $Candidate -PathType Leaf)) { return $false }
    try {
        $Version = & $Candidate --version 2>$null
        return ($LASTEXITCODE -eq 0 -and $Version -match ('^uv ' + [regex]::Escape($PotbotUvVersion) + '( |$)'))
    }
    catch { return $false }
}

try {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
        throw 'Use start.sh on Linux or macOS.'
    }
    if ($PotbotOriginalArguments.Count -eq 1 -and $PotbotOriginalArguments[0] -eq 'stop') {
        # Shutdown must work offline and must not install or upgrade anything.
        & (Join-Path $PotbotRoot 'stop.ps1')
        exit $LASTEXITCODE
    }
    if ($PotbotOriginalArguments.Count -eq 0 -or
        ($PotbotOriginalArguments.Count -eq 1 -and $PotbotOriginalArguments[0] -eq 'start')) {
        $PotbotSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $PotbotStopMutex = [Threading.Mutex]::new($false, ('Global\Potbot.Stop.' + $PotbotSid))
        $PotbotOwnsStopMutex = $false
        try {
            try { $PotbotOwnsStopMutex = $PotbotStopMutex.WaitOne(0) }
            catch [Threading.AbandonedMutexException] { $PotbotOwnsStopMutex = $true }
            if (-not $PotbotOwnsStopMutex) { throw 'Potbot is stopping. Wait for stop.bat to finish.' }
            $PotbotStartMutex = [Threading.Mutex]::new($false, ('Global\Potbot.Start.' + $PotbotSid))
            try { $PotbotOwnsStartMutex = $PotbotStartMutex.WaitOne(0) }
            catch [Threading.AbandonedMutexException] { $PotbotOwnsStartMutex = $true }
            if (-not $PotbotOwnsStartMutex) {
                Write-PotbotProgress 'Potbot is already starting or its desktop is open. Use stop.bat to stop it.'
                exit 1
            }
            $PotbotStopEvent = [Threading.EventWaitHandle]::new($false, [Threading.EventResetMode]::ManualReset, ('Global\Potbot.Start.Stop.' + $PotbotSid))
            $PotbotRuntimeEvent = [Threading.EventWaitHandle]::new($false, [Threading.EventResetMode]::ManualReset, ('Global\Potbot.Start.Runtime.' + $PotbotSid))
            $PotbotStopEvent.Reset() | Out-Null
            $PotbotRuntimeEvent.Reset() | Out-Null
            # The Python lease checks this too, closing the race where stop
            # arrives between Process.Start(uv) and Python importing Potbot.
            $env:POTBOT_START_STOP_EVENT = 'Global\Potbot.Start.Stop.' + $PotbotSid
        }
        finally {
            if ($PotbotOwnsStopMutex) { $PotbotStopMutex.ReleaseMutex() }
            $PotbotStopMutex.Dispose()
        }
    }
    $SelectedTemporaryRoot = if ($env:POTBOT_TEMP_ROOT) { $env:POTBOT_TEMP_ROOT } else { Join-Path $PotbotRoot '.potbot\temporary' }
    $PotbotTemporaryRoot = [System.IO.Path]::GetFullPath($SelectedTemporaryRoot)
    [System.IO.Directory]::CreateDirectory($PotbotTemporaryRoot) | Out-Null
    $Probe = Join-Path $PotbotTemporaryRoot ('.access-probe-' + [guid]::NewGuid().ToString('N'))
    $MovedProbe = $Probe + '-renamed'
    try {
        [System.IO.File]::WriteAllText($Probe, 'potbot-scratch-probe')
        [System.IO.File]::Move($Probe, $MovedProbe)
        if ([System.IO.File]::ReadAllText($MovedProbe) -cne 'potbot-scratch-probe') { throw 'Scratch readback failed.' }
        [System.IO.File]::Delete($MovedProbe)
    }
    finally {
        [System.IO.File]::Delete($Probe)
        [System.IO.File]::Delete($MovedProbe)
    }
    Write-PotbotProgress "1/4 Checking uv $PotbotUvVersion"
    $LocalUv = Join-Path $PotbotUvDirectory 'uv.exe'
    $PathUv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (Test-PotbotUv $LocalUv) { $PotbotUv = $LocalUv }
    elseif ($PathUv -and (Test-PotbotUv $PathUv.Source)) { $PotbotUv = $PathUv.Source }
    else {
        Write-PotbotProgress "Downloading uv $PotbotUvVersion from Astral"
        New-Item -ItemType Directory -Path $PotbotUvDirectory -Force | Out-Null
        $Installer = Join-Path $PotbotTemporaryRoot ('potbot-uv-' + [guid]::NewGuid().ToString('N') + '.ps1')
        $OldUnmanagedInstall = $env:UV_UNMANAGED_INSTALL
        $OldNoModifyPath = $env:UV_NO_MODIFY_PATH
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri "https://astral.sh/uv/$PotbotUvVersion/install.ps1" -OutFile $Installer
            $env:UV_UNMANAGED_INSTALL = $PotbotUvDirectory
            $env:UV_NO_MODIFY_PATH = '1'
            $Shell = Join-Path $PSHOME 'powershell.exe'
            if (-not (Test-Path -LiteralPath $Shell)) { $Shell = Join-Path $PSHOME 'pwsh.exe' }
            $Code = Invoke-PotbotProcess $Shell @('-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $Installer)
            if ($Code -ne 0) { exit $Code }
        }
        finally {
            Remove-Item -LiteralPath $Installer -Force -ErrorAction SilentlyContinue
            $env:UV_UNMANAGED_INSTALL = $OldUnmanagedInstall
            $env:UV_NO_MODIFY_PATH = $OldNoModifyPath
        }
        $PotbotUv = $LocalUv
        if (-not (Test-PotbotUv $PotbotUv)) { throw 'The pinned uv installation could not be verified.' }
    }

    $env:POTBOT_PROJECT_ROOT = $PotbotRoot
    $env:UV_PROJECT_ENVIRONMENT = Join-Path $PotbotRoot '.venv'
    if (-not $env:UV_CACHE_DIR) { $env:UV_CACHE_DIR = Join-Path $PotbotRoot '.potbot\cache\uv' }
    if (-not $env:UV_PYTHON_INSTALL_DIR) {
        $LocalAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
        if (-not $LocalAppData) { throw 'Windows local application data is unavailable.' }
        $env:UV_PYTHON_INSTALL_DIR = Join-Path $LocalAppData 'Potbot\runtime\python'
    }

    Write-PotbotProgress '2/4 Ensuring managed Python 3.12 (download progress follows when needed)'
    $Code = Invoke-PotbotProcess $PotbotUv @('python', 'install', '3.12', '--no-bin', '--no-registry')
    if ($Code -ne 0) { exit $Code }
    $ManagedPython = Invoke-PotbotProcess $PotbotUv @('python', 'find', '--system', '--no-project', '--managed-python', '--no-python-downloads', '3.12') -CaptureOutput
    if ($ManagedPython.Code -ne 0) { exit $ManagedPython.Code }
    if (-not [IO.Path]::IsPathRooted($ManagedPython.Output) -or -not (Test-Path -LiteralPath $ManagedPython.Output -PathType Leaf)) {
        throw 'The installed managed Python executable could not be identified.'
    }
    # Windows Firewall matches the real process image, including the target of a uv junction.
    $VersionedPython = Invoke-PotbotProcess $ManagedPython.Output @('-I', '-B', '-X', 'utf8', '-c', 'import os, sys; print(os.path.realpath(sys.executable, strict=True))') -CaptureOutput
    if ($VersionedPython.Code -ne 0) { exit $VersionedPython.Code }
    if (-not [IO.Path]::IsPathRooted($VersionedPython.Output) -or -not (Test-Path -LiteralPath $VersionedPython.Output -PathType Leaf)) {
        throw 'The versioned managed Python executable could not be identified.'
    }
    Write-PotbotProgress '3/4 Installing locked Python dependencies and all runtime extras'
    $Code = Invoke-PotbotProcess $PotbotUv @('sync', '--project', $PotbotRoot, '--locked', '--all-extras', '--no-dev', '--python', $VersionedPython.Output, '--managed-python')
    if ($Code -ne 0) { exit $Code }
    Write-PotbotProgress '4/4 Starting Potbot'
    if ($PotbotRuntimeEvent) { $PotbotRuntimeEvent.Set() | Out-Null }
    $Code = Invoke-PotbotProcess $PotbotUv (@('run', '--project', $PotbotRoot, '--no-sync', 'python', '-m', 'potbot.startup') + $PotbotOriginalArguments)
    exit $Code
}
catch [System.OperationCanceledException] {
    Write-PotbotProgress 'Startup cancelled by stop.bat.'
    exit 130
}
catch {
    Write-PotbotProgress "Startup failed: $($_.Exception.Message)"
    exit 1
}
finally {
    if ($PotbotRuntimeEvent) { $PotbotRuntimeEvent.Dispose() }
    if ($PotbotStopEvent) { $PotbotStopEvent.Dispose() }
    if ($PotbotOwnsStartMutex) { $PotbotStartMutex.ReleaseMutex() }
    if ($PotbotStartMutex) { $PotbotStartMutex.Dispose() }
}
