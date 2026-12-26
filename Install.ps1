[CmdletBinding()]
param(
    [string]$CodexHome = $env:CODEX_HOME
)

$ErrorActionPreference = 'Stop'
$skillName = 'infeed-video-director'
$existingSkillBackup = $null
$installerLock = $null
$stagingSkill = $null

function Get-RealDirectory {
    param([Parameter(Mandatory)][string]$Path)
    $item = Get-Item -LiteralPath $Path -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Expected an ordinary directory: $Path"
    }
    $expected = [IO.Path]::GetFullPath($Path)
    if ($item.FullName -ne $expected) { throw "Unexpected directory path: $Path" }
    $item.FullName
}

function Initialize-Directory {
    param([Parameter(Mandatory)][string]$Path)
    [IO.Directory]::CreateDirectory($Path) | Out-Null
    Get-RealDirectory -Path $Path
}

function Confirm-RequiredFile {
    param([Parameter(Mandatory)][string]$Path)
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -or $item.Length -eq 0 -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Missing or invalid package file: $Path"
    }
}

try {
    $skillPayload = Get-RealDirectory -Path $PSScriptRoot
    $requiredFiles = @(
        'SKILL.md'
        'agents\openai.yaml'
        'references\magi-2-api.md'
        'references\short-video-direction.md'
        'scripts\magi2_sand.py'
        'scripts\Invoke-Magi2.ps1'
        'scripts\Magi2Credential.ps1'
    )
    $sourceItems = foreach ($name in @('SKILL.md', 'agents', 'references', 'scripts')) {
        Get-Item -LiteralPath (Join-Path $skillPayload $name) -Force
    }
    $payloadItems = @($sourceItems)
    foreach ($sourceItem in $sourceItems) {
        if ($sourceItem.PSIsContainer -and
            -not ($sourceItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            $payloadItems += @(Get-ChildItem -LiteralPath $sourceItem.FullName -Force -Recurse)
        }
    }
    foreach ($entry in $payloadItems) {
        if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Package must be extracted as ordinary files and directories."
        }
    }
    foreach ($requiredFile in $requiredFiles) {
        Confirm-RequiredFile -Path (Join-Path $skillPayload $requiredFile)
    }
    $entrypoint = [IO.File]::ReadAllText((Join-Path $skillPayload 'SKILL.md'))
    if ($entrypoint -notmatch '\A---\r?\nname: infeed-video-director\r?\n' -or
        $entrypoint -notmatch 'references/magi-2-api\.md') {
        throw 'The package does not contain the MAGI-2 director entry point.'
    }

    if ([string]::IsNullOrWhiteSpace($CodexHome)) {
        $CodexHome = Join-Path ([Environment]::GetFolderPath('UserProfile')) '.codex'
    }
    $codexRoot = Initialize-Directory -Path ([IO.Path]::GetFullPath($CodexHome))
    $skillRoot = Initialize-Directory -Path (Join-Path $codexRoot 'skills')
    $workRoot = Initialize-Directory -Path (Join-Path $codexRoot '.magi2-install')
    $targetSkill = Join-Path $skillRoot $skillName
    $installLockPath = Join-Path $workRoot 'install.lock'
    if (Test-Path -LiteralPath $installLockPath) {
        $lockItem = Get-Item -LiteralPath $installLockPath -Force
        if ($lockItem.PSIsContainer -or ($lockItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'The installer lock path is not a regular file.'
        }
    }
    try {
        $installerLock = [IO.File]::Open($installLockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    } catch [IO.IOException] {
        throw 'Another MAGI-2 installer holds the installation lock.'
    }

    $installId = [Guid]::NewGuid().ToString('N')
    $stagingSkill = Join-Path $workRoot ('staged-' + $installId)
    $stagingSkill = Initialize-Directory -Path $stagingSkill
    foreach ($child in $sourceItems) {
        Copy-Item -LiteralPath $child.FullName -Destination $stagingSkill -Recurse -Force
    }
    foreach ($file in $payloadItems) {
        if ($file.PSIsContainer) { continue }
        $relativePath = $file.FullName.Substring($skillPayload.Length + 1)
        $stagedFile = Join-Path $stagingSkill $relativePath
        if ((Get-FileHash -LiteralPath $file.FullName).Hash -ne (Get-FileHash -LiteralPath $stagedFile).Hash) {
            throw "Copied package file failed integrity validation: $relativePath"
        }
    }

    $previousSkill = $null
    $backupTarget = $null
    if (Test-Path -LiteralPath $targetSkill) {
        $previousSkill = Get-RealDirectory -Path $targetSkill
        # Older standalone skills still link to these two references.
        $legacyReferences = @('seedance-prompts.md', 'seedance-fast-prompts.md')
        $oldReferences = Join-Path $previousSkill 'references'
        $newReferences = Join-Path $stagingSkill 'references'
        if (Test-Path -LiteralPath $oldReferences -PathType Container) {
            if (-not ((Get-Item -LiteralPath $oldReferences -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                foreach ($legacyReference in $legacyReferences) {
                    $sourceReference = Join-Path $oldReferences $legacyReference
                    $stagedReference = Join-Path $newReferences $legacyReference
                    if ((Test-Path -LiteralPath $sourceReference -PathType Leaf) -and
                        -not (Test-Path -LiteralPath $stagedReference) -and
                        -not ((Get-Item -LiteralPath $sourceReference -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                        Copy-Item -LiteralPath $sourceReference -Destination $stagedReference
                    }
                }
            }
        }
        $backupsRoot = Initialize-Directory -Path (Join-Path $codexRoot 'backups')
        $skillBackups = Initialize-Directory -Path (Join-Path $backupsRoot $skillName)
        $backupTarget = Join-Path $skillBackups ((Get-Date).ToString('yyyyMMdd-HHmmss') + '-' + $installId)
        if (Test-Path -LiteralPath $backupTarget) { throw 'The backup path already exists.' }
    }

    $runner = Join-Path $stagingSkill 'scripts\Invoke-Magi2.ps1'
    & $runner --help | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Install Python 3 before installing the MAGI-2 skill.' }

    if ($null -ne $previousSkill) {
        Move-Item -LiteralPath $previousSkill -Destination $backupTarget
        $existingSkillBackup = $backupTarget
    }
    $published = $false
    try {
        Move-Item -LiteralPath $stagingSkill -Destination $targetSkill
        $published = $true
    } catch {
        $installError = $_
        try {
            if ($published) {
                $confirmedTarget = Get-RealDirectory -Path $targetSkill
                if ($confirmedTarget -ne (Join-Path $skillRoot $skillName)) { throw 'Unexpected install target.' }
                Move-Item -LiteralPath $confirmedTarget -Destination $stagingSkill
            }
            if ($null -ne $existingSkillBackup) {
                $confirmedBackup = Get-RealDirectory -Path $existingSkillBackup
                Move-Item -LiteralPath $confirmedBackup -Destination $targetSkill
            }
        } catch {
            throw "Installation failed and automatic restoration could not finish. Backup: $existingSkillBackup"
        }
        throw $installError
    }

    Write-Host "MAGI-2 director installed: $targetSkill"
    if ($null -ne $existingSkillBackup) { Write-Host "Previous director backup: $existingSkillBackup" }
    Write-Host 'Reopen Codex and start a new chat to load the installed skill.'
} finally {
    if ($null -ne $stagingSkill -and (Test-Path -LiteralPath $stagingSkill)) {
        $confirmedStage = Get-RealDirectory -Path $stagingSkill
        if ($confirmedStage -eq (Join-Path $workRoot ('staged-' + $installId))) {
            Remove-Item -LiteralPath $confirmedStage -Recurse -Force
        }
    }
    if ($null -ne $installerLock) { $installerLock.Dispose() }
}
