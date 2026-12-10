function Get-Magi2CredentialPath {
    $local = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
    if ([string]::IsNullOrWhiteSpace($local)) {
        throw 'Windows LocalApplicationData is unavailable.'
    }
    return Join-Path $local 'InfeedVideoDirector\Magi2\sand-api-key.dpapi'
}

function Initialize-Magi2Dpapi {
    if (-not ('System.Security.Cryptography.ProtectedData' -as [type])) {
        Add-Type -AssemblyName System.Security -ErrorAction Stop
    }
}

function Move-Magi2KeyFile {
    param([string] $Source, [string] $Destination)

    if (-not ('InfeedVideoDirector.Magi2CredentialFile' -as [type])) {
        Add-Type -TypeDefinition @'
using System.ComponentModel;
using System.Runtime.InteropServices;

namespace InfeedVideoDirector
{
    public static class Magi2CredentialFile
    {
        [DllImport("kernel32.dll", EntryPoint = "MoveFileExW", CharSet = CharSet.Unicode,
            SetLastError = true, ExactSpelling = true)]
        private static extern bool MoveFileEx(string source, string destination, uint flags);

        public static void Replace(string source, string destination)
        {
            const uint replaceExisting = 1;
            const uint writeThrough = 8;
            if (!MoveFileEx(source, destination, replaceExisting | writeThrough))
                throw new Win32Exception(Marshal.GetLastWin32Error());
        }
    }
}
'@
    }
    [InfeedVideoDirector.Magi2CredentialFile]::Replace($Source, $Destination)
}


function Write-Magi2Key {
    param(
        [Parameter(Mandatory = $true)]
        [object] $Key,

        [string] $Path = (Get-Magi2CredentialPath)
    )

    Initialize-Magi2Dpapi
    $keyBytes = $null
    $encrypted = $null
    $pending = $null
    $keyPointer = [IntPtr]::Zero
    try {
        if ($Key -is [Security.SecureString]) {
            if ($Key.Length -eq 0) {
                throw 'Enter the Sand API key.'
            }
            $keyPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Key)
            $keyBytes = New-Object 'byte[]' $Key.Length
            for ($index = 0; $index -lt $keyBytes.Length; $index++) {
                $character = [Runtime.InteropServices.Marshal]::ReadInt16($keyPointer, 2 * $index)
                if ($character -lt 33 -or $character -gt 126) {
                    throw 'The API key must contain only printable ASCII characters without spaces.'
                }
                $keyBytes[$index] = [byte]$character
            }
        } elseif ($Key -is [string] -and $Key -cmatch '\A[\x21-\x7E]+\z') {
            $keyBytes = [Text.Encoding]::ASCII.GetBytes($Key)
        } else {
            throw 'Enter a Sand API key without spaces.'
        }

        $encrypted = [Security.Cryptography.ProtectedData]::Protect(
            $keyBytes, $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
        $directory = [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($Path))
        [IO.Directory]::CreateDirectory($directory) | Out-Null
        $pending = Join-Path $directory ('.sand-key-' + [Guid]::NewGuid().ToString('N') + '.tmp')
        [IO.File]::WriteAllBytes($pending, $encrypted)
        Move-Magi2KeyFile -Source $pending -Destination $Path
    } finally {
        if ($keyPointer -ne [IntPtr]::Zero) {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($keyPointer)
        }
        if ($null -ne $keyBytes) {
            [Array]::Clear($keyBytes, 0, $keyBytes.Length)
        }
        if ($null -ne $encrypted) {
            [Array]::Clear($encrypted, 0, $encrypted.Length)
        }
        if ($pending -and [IO.File]::Exists($pending)) {
            [IO.File]::Delete($pending)
        }
    }
}

function Read-Magi2Key {
    param([string] $Path = (Get-Magi2CredentialPath))

    if (-not [IO.File]::Exists($Path)) {
        return $null
    }
    Initialize-Magi2Dpapi
    $keyBytes = $null
    try {
        $encrypted = [IO.File]::ReadAllBytes($Path)
        $keyBytes = [Security.Cryptography.ProtectedData]::Unprotect(
            $encrypted, $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
        foreach ($character in $keyBytes) {
            if ($character -lt 33 -or $character -gt 126) {
                throw 'The saved Sand API key has invalid data.'
            }
        }
        if ($keyBytes.Length -eq 0) {
            throw 'The saved Sand API key is empty.'
        }
        return [Text.Encoding]::ASCII.GetString($keyBytes)
    } finally {
        if ($null -ne $keyBytes) {
            [Array]::Clear($keyBytes, 0, $keyBytes.Length)
        }
    }
}
