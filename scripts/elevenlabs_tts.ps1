[CmdletBinding()]
param(
    [switch]$ListVoices,
    [string]$PageToken,
    [string]$TextFile,
    [string]$VoiceId,
    [string]$OutputPath,
    [string]$ModelId,
    [string]$Language,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$nodePath = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin\node.exe'
if (-not (Test-Path -LiteralPath $nodePath -PathType Leaf)) {
    $installedNode = Get-Command node.exe -CommandType Application -ErrorAction SilentlyContinue
    if (-not $installedNode) {
        throw 'Node.js is required. Install Node.js or use the runtime bundled with Codex.'
    }
    $nodePath = $installedNode.Source
}
$scriptPath = Join-Path $PSScriptRoot 'elevenlabs_tts.cjs'
$credentialPath = Join-Path $env:USERPROFILE '.codex\skills\elevenlabs-local-stt\private\api-key.dpapi'
$nodeArgs = @($scriptPath, '--credential-stdin')
if ($ListVoices) { $nodeArgs += '--list-voices' }
if ($PageToken) { $nodeArgs += @('--page-token', $PageToken) }
if ($TextFile) { $nodeArgs += @('--text-file', $TextFile) }
if ($VoiceId) { $nodeArgs += @('--voice-id', $VoiceId) }
if ($OutputPath) { $nodeArgs += @('--out', $OutputPath) }
if ($ModelId) { $nodeArgs += @('--model-id', $ModelId) }
if ($Language) { $nodeArgs += @('--language', $Language) }
if ($DryRun) { $nodeArgs += '--dry-run' }

if ($DryRun) {
    & $nodePath @nodeArgs
    exit $LASTEXITCODE
}

try {
    Add-Type -AssemblyName System.Security
    $encrypted = [IO.File]::ReadAllBytes($credentialPath)
    try {
        $plain = [Security.Cryptography.ProtectedData]::Unprotect($encrypted, $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
    } finally {
        [Array]::Clear($encrypted, 0, $encrypted.Length)
    }
    try {
        $secret = [Text.Encoding]::UTF8.GetString($plain)
        if ([string]::IsNullOrWhiteSpace($secret)) { throw 'Empty credential' }
        # The key travels only through the child process stdin; it is not an argument or environment variable.
        $secret | & $nodePath @nodeArgs
        $exitCode = $LASTEXITCODE
    } finally {
        $secret = $null
        [Array]::Clear($plain, 0, $plain.Length)
    }
    exit $exitCode
} catch {
    [Console]::Error.WriteLine('Unable to use the existing encrypted ElevenLabs credential in this Windows session.')
    exit 1
}
