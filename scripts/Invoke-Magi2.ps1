$ErrorActionPreference = 'Stop'

$arguments = $args
$diagnose = $arguments.Count -gt 0 -and $arguments[0] -eq 'credential-status'
if ($diagnose -and $arguments.Count -ne 1) {
    throw 'Usage: Invoke-Magi2.ps1 credential-status'
}
$requiresKey = ($arguments.Count -gt 0 -and $arguments[0] -in @(
    'upload', 'submit', 'status', 'resume', 'recover', 'download', 'result') -and
    $arguments -notcontains '--help' -and $arguments -notcontains '-h')

$injected = $false
try {
    if ($requiresKey -or $diagnose) {
        $mode = [string]$ExecutionContext.SessionState.LanguageMode
        $key = $env:SAND_API_KEY
        $source = 'environment'
        if (-not [string]::IsNullOrWhiteSpace($key)) {
            $status = if ($key.Trim() -cmatch '\A[\x21-\x7E]+\z') { 'ready' } else { 'invalid_environment' }
        } else {
            $source = 'dpapi'
            if ($mode -ne 'FullLanguage') {
                $status = 'blocked_language_mode'
            } else {
                try {
                    . (Join-Path $PSScriptRoot 'Magi2Credential.ps1')
                    $key = Read-Magi2Key
                    $status = if ($key) { 'ready' } else { 'missing' }
                } catch {
                    $status = 'unreadable'
                }
            }
        }

        if ($diagnose) {
            [ordered]@{status = $status; source = $source; languageMode = $mode} |
                ConvertTo-Json -Compress
            if ($status -eq 'ready') { exit 0 }
            exit 1
        }
        switch ($status) {
            'blocked_language_mode' {
                throw "Windows PowerShell $mode blocks local Sand credential access. Use the authorized Windows desktop account and run credential-status there."
            }
            'missing' {
                throw 'No Sand credential is saved for this Windows account. Use the authorized account or install the internal package as this account.'
            }
            'unreadable' {
                throw 'The saved Sand credential cannot be read in this session. Compare credential-status in Codex and in the authorized Windows desktop account before changing the credential.'
            }
            'invalid_environment' {
                throw 'The configured SAND_API_KEY environment value has an invalid format.'
            }
        }
        if ($source -eq 'dpapi') {
            $env:SAND_API_KEY = $key
            $injected = $true
        }
        $key = $null
    }

    $adapter = Join-Path $PSScriptRoot 'magi2_sand.py'
    if (-not (Test-Path -LiteralPath $adapter -PathType Leaf)) {
        throw 'The MAGI-2 Python adapter is missing.'
    }

    $portable = Join-Path (Split-Path $PSScriptRoot -Parent) 'runtime\python\python.exe'
    $bundled = if ($env:USERPROFILE) {
        Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
    }
    $pythonArguments = @()
    if (Test-Path -LiteralPath $portable -PathType Leaf) {
        $python = $portable
    } elseif ($bundled -and (Test-Path -LiteralPath $bundled -PathType Leaf)) {
        $python = $bundled
    } else {
        $installedPython = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue
        if ($installedPython) {
            $python = $installedPython.Source
        } else {
            $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue
            if (-not $launcher) {
                throw 'Python 3 is missing. Run the MAGI-2 installation package again.'
            }
            $python = $launcher.Source
            $pythonArguments = @('-3')
        }
    }

    & $python @pythonArguments '-B' $adapter @arguments
    $exitCode = $LASTEXITCODE
} finally {
    $key = $null
    if ($injected) {
        Remove-Item Env:SAND_API_KEY
    }
}
exit $exitCode
