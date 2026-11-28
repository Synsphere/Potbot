# Native Windows qualification without installing Python, uv, or model weights.
$ErrorActionPreference = 'Stop'
$ProjectSource = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$TemporaryParent = Join-Path $ProjectSource '.potbot\temporary'
$TemporaryRoot = Join-Path $TemporaryParent ('potbot launcher smoke ' + [guid]::NewGuid().ToString('N'))
$Project = Join-Path $TemporaryRoot 'project with spaces'
$Log = Join-Path $TemporaryRoot 'calls.log'
$Shell = Join-Path $PSHOME 'powershell.exe'
if (-not (Test-Path -LiteralPath $Shell)) { $Shell = Join-Path $PSHOME 'pwsh.exe' }

function Assert-True([bool] $Condition, [string] $Message) {
    if (-not $Condition) { throw $Message }
}

function Quote-Native([AllowEmptyString()][string] $Value) {
    $Quoted = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    return '"' + [regex]::Replace($Quoted, '(\\+)$', '$1$1') + '"'
}

function Invoke-Launcher([string] $Executable, [string] $NativeArguments) {
    $Info = New-Object System.Diagnostics.ProcessStartInfo
    $Info.FileName = $Executable
    $Info.Arguments = $NativeArguments
    $Info.UseShellExecute = $false
    $Info.RedirectStandardInput = $true
    $Info.RedirectStandardOutput = $true
    $Info.RedirectStandardError = $true
    $Process = [System.Diagnostics.Process]::Start($Info)
    try {
        $Process.StandardInput.WriteLine('credential prompt input')
        $Process.StandardInput.Close()
        $Stdout = $Process.StandardOutput.ReadToEnd()
        $Stderr = $Process.StandardError.ReadToEnd()
        $Process.WaitForExit()
        return @{ Code = $Process.ExitCode; Out = $Stdout; Err = $Stderr }
    }
    finally { $Process.Dispose() }
}

function Get-Records([string] $Prefix) {
    $Records = @()
    foreach ($Line in Get-Content -LiteralPath $Log) {
        if ($Line.StartsWith($Prefix + ' ')) {
            $Decoded = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Line.Substring(2)))
            $Records += ,($Decoded.Split([char]0))
        }
    }
    return ,$Records
}

$EnvironmentNames = @('POTBOT_LAUNCH_LOG', 'POTBOT_APPLICATION_CODE', 'POTBOT_FAIL_STAGE', 'POTBOT_FAIL_CODE', 'UV_CACHE_DIR', 'UV_PYTHON_INSTALL_DIR', 'TEMP', 'TMP', 'TMPDIR', 'POTBOT_TEMP_ROOT')
$SavedEnvironment = @{}
foreach ($Name in $EnvironmentNames) { $SavedEnvironment[$Name] = [Environment]::GetEnvironmentVariable($Name) }
try {
    New-Item -ItemType Directory -Path (Join-Path $Project '.potbot\runtime\uv') -Force | Out-Null
    $env:TEMP = $TemporaryRoot
    $env:TMP = $TemporaryRoot
    $env:TMPDIR = $TemporaryRoot
    $env:POTBOT_TEMP_ROOT = $null
    Copy-Item -LiteralPath (Join-Path $ProjectSource 'start.ps1') -Destination $Project
    Copy-Item -LiteralPath (Join-Path $ProjectSource 'start.bat') -Destination $Project
    $FakeUv = Join-Path $Project '.potbot\runtime\uv\uv.exe'
    Add-Type -OutputAssembly $FakeUv -OutputType ConsoleApplication -TypeDefinition @'
using System;
using System.IO;
using System.Text;
public static class FakeUv {
    static void Record(string prefix, string[] values) {
        string encoded = Convert.ToBase64String(Encoding.UTF8.GetBytes(string.Join("\0", values)));
        File.AppendAllText(Environment.GetEnvironmentVariable("POTBOT_LAUNCH_LOG"), prefix + " " + encoded + "\n");
    }
    public static int Main(string[] args) {
        if (args.Length == 1 && args[0] == "--version") {
            Console.WriteLine("uv 0.12.23 (Windows smoke fixture)"); return 0;
        }
        Record("A", args);
        Record("T", new string[] {
            Environment.GetEnvironmentVariable("TEMP"), Environment.GetEnvironmentVariable("TMP"),
            Environment.GetEnvironmentVariable("TMPDIR"), Environment.GetEnvironmentVariable("POTBOT_TEMP_ROOT") });
        if (args[0] == Environment.GetEnvironmentVariable("POTBOT_FAIL_STAGE"))
            return int.Parse(Environment.GetEnvironmentVariable("POTBOT_FAIL_CODE"));
        if (args[0] == "python" && args[1] == "find") {
            Console.WriteLine(Path.Combine(Environment.GetEnvironmentVariable("POTBOT_PROJECT_ROOT"), ".potbot", "runtime", "uv", "uv.exe"));
            return 0;
        }
        if (args[0] == "-I") {
            Console.WriteLine(Path.Combine(Environment.GetEnvironmentVariable("POTBOT_PROJECT_ROOT"), ".potbot", "runtime", "uv", "python.exe"));
            return 0;
        }
        if (args[0] == "run") {
            Record("I", new string[] { Console.In.ReadToEnd() });
            Record("E", new string[] {
                Environment.GetEnvironmentVariable("POTBOT_PROJECT_ROOT"),
                Environment.GetEnvironmentVariable("UV_PROJECT_ENVIRONMENT"),
                Environment.GetEnvironmentVariable("UV_CACHE_DIR"),
                Environment.GetEnvironmentVariable("UV_PYTHON_INSTALL_DIR") });
            Console.WriteLine("shared startup reached");
            return int.Parse(Environment.GetEnvironmentVariable("POTBOT_APPLICATION_CODE"));
        }
        return 0;
    }
}
'@
    $FakeVersionedPython = Join-Path (Split-Path -Parent $FakeUv) 'python.exe'
    Copy-Item -LiteralPath $FakeUv -Destination $FakeVersionedPython
    $env:POTBOT_LAUNCH_LOG = $Log
    $env:POTBOT_APPLICATION_CODE = '23'
    $env:POTBOT_FAIL_STAGE = $null
    $env:UV_CACHE_DIR = $null
    $env:UV_PYTHON_INSTALL_DIR = $null
    $Original = @('dependencies', 'status', 'two words', '', 'literal"quote', 'C:\model path\', 'literal & value')
    $LauncherArguments = @('-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $Project 'start.ps1')) + $Original
    $Result = Invoke-Launcher $Shell (($LauncherArguments | ForEach-Object { Quote-Native $_ }) -join ' ')
    Assert-True ($Result.Code -eq 23) ('PowerShell exit code was not preserved: ' + $Result.Err)
    $Calls = Get-Records 'A'
    Assert-True ($Calls.Count -eq 5) 'Expected Python install and resolution, locked sync, then application startup.'
    Assert-True (($Calls[0] -join '|') -eq 'python|install|3.12|--no-bin|--no-registry') 'Managed Python was not installed.'
    Assert-True (($Calls[1] -join '|') -eq 'python|find|--system|--no-project|--managed-python|--no-python-downloads|3.12') 'Expected managed interpreter resolution.'
    Assert-True ($Calls[2][0] -eq '-I' -and $Calls[2][-1] -like '*realpath*') 'Expected canonical interpreter resolution.'
    $ExpectedSync = @('sync', '--project', $Project, '--locked', '--all-extras', '--no-dev', '--python', $FakeVersionedPython, '--managed-python')
    Assert-True (($Calls[3] -join [char]0) -ceq ($ExpectedSync -join [char]0)) 'Expected locked all-extras/no-dev synchronization.'
    $ExpectedRun = @('run', '--project', $Project, '--no-sync', 'python', '-m', 'potbot.startup') + $Original
    Assert-True (($Calls[4] -join [char]0) -ceq ($ExpectedRun -join [char]0)) 'PowerShell failed to preserve arguments.'
    $InputRecords = Get-Records 'I'
    Assert-True ($InputRecords[0][0].Trim() -eq 'credential prompt input') 'PowerShell failed to preserve stdin.'
    $EnvironmentRecords = Get-Records 'E'
    $LocalAppData = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
    $ExpectedEnvironment = @($Project, (Join-Path $Project '.venv'), (Join-Path $Project '.potbot\cache\uv'), (Join-Path $LocalAppData 'Potbot\runtime\python'))
    Assert-True (($EnvironmentRecords[0] -join [char]0) -ceq ($ExpectedEnvironment -join [char]0)) 'Unexpected project environment or per-user Python path.'
    $ExpectedTemporaryRoot = Join-Path $Project '.potbot\temporary'
    foreach ($Record in (Get-Records 'T')) {
        Assert-True (($Record -join [char]0) -ceq ((@($ExpectedTemporaryRoot) * 4) -join [char]0)) 'Child temporary files were not project-local.'
    }

    Remove-Item -LiteralPath $Log
    $env:POTBOT_FAIL_STAGE = 'sync'
    $env:POTBOT_FAIL_CODE = '31'
    $Result = Invoke-Launcher $Shell (($LauncherArguments | ForEach-Object { Quote-Native $_ }) -join ' ')
    Assert-True ($Result.Code -eq 31) 'Synchronization error code was not preserved.'
    Assert-True ((Get-Records 'A').Count -eq 4) 'Application started after failed synchronization.'

    Remove-Item -LiteralPath $Log
    $env:POTBOT_FAIL_STAGE = $null
    $env:POTBOT_TEMP_ROOT = $TemporaryRoot
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $TemporaryRoot 'custom Python path'
    $BatchCommand = '/d /s /c ""' + (Join-Path $Project 'start.bat') + '" dependencies status "two words" "literal & value""'
    $Result = Invoke-Launcher $env:ComSpec $BatchCommand
    Assert-True ($Result.Code -eq 23) ('BAT exit code was not preserved: ' + $Result.Err)
    $Calls = Get-Records 'A'
    $ExpectedBatch = @('run', '--project', $Project, '--no-sync', 'python', '-m', 'potbot.startup', 'dependencies', 'status', 'two words', 'literal & value')
    Assert-True (($Calls[4] -join [char]0) -ceq ($ExpectedBatch -join [char]0)) 'BAT failed to preserve quoted arguments.'
    Assert-True ((Get-Records 'I')[0][0].Trim() -eq 'credential prompt input') 'BAT failed to preserve stdin.'
    Assert-True ((Get-Records 'E')[0][3] -ceq $env:UV_PYTHON_INSTALL_DIR) 'Explicit Python install directory was not preserved.'
    foreach ($Record in (Get-Records 'T')) {
        Assert-True (($Record -join [char]0) -ceq ((@($TemporaryRoot) * 4) -join [char]0)) 'Explicit temporary root was not forwarded.'
    }
    Write-Output 'Windows PowerShell/BAT launcher smoke passed: paths, arguments, stdin, dependencies and exit codes.'
}
finally {
    foreach ($Name in $EnvironmentNames) { [Environment]::SetEnvironmentVariable($Name, $SavedEnvironment[$Name]) }
    $ResolvedTemporaryRoot = [System.IO.Path]::GetFullPath($TemporaryRoot)
    $ExpectedParent = [System.IO.Path]::GetFullPath($TemporaryParent).TrimEnd('\') + '\'
    if (-not $ResolvedTemporaryRoot.StartsWith($ExpectedParent, [StringComparison]::OrdinalIgnoreCase)) { throw 'Refusing cleanup outside the owned workspace scratch root.' }
    Remove-Item -LiteralPath $ResolvedTemporaryRoot -Recurse -Force
}
