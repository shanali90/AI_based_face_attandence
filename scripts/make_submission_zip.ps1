[CmdletBinding()]
param(
    [string]$OutputName = ""
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$DateStamp = Get-Date -Format "yyyyMMdd"
if ([string]::IsNullOrWhiteSpace($OutputName)) {
    $OutputName = "Presence_Submission_$DateStamp.zip"
}
$ZipPath = Join-Path $RepoRoot $OutputName

# Clean up any prior submission zip archives before creating the fresh archive
Get-ChildItem -Path $RepoRoot -Filter "Presence_Submission_*.zip" -File -ErrorAction SilentlyContinue | Remove-Item -Force

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$IncludedRootFiles = @(
    "Presence_Final_Report.pdf",
    "README.md",
    "requirements.txt",
    "requirements-dev.txt",
    "pyproject.toml",
    ".env.example",
    ".gitignore",
    "Procfile",
    "render.yaml",
    "run.py",
    "seed.py",
    "pytest.ini",
    "package.json",
    "package-lock.json",
    "playwright.config.js"
)

$IncludedDirectories = @(
    "00_IMPORTANT_FOR_SUPERVISOR",
    "app",
    "docs",
    "tests",
    "scripts"
)

$ExcludedPathPatterns = @(
    '(^|[\\/])\.venv([\\/]|$)',
    '(^|[\\/])node_modules([\\/]|$)',
    '(^|[\\/])\.env$',
    '(^|[\\/])\.env\.(?!example$)[^\\/]+$',
    '(^|[\\/])instance([\\/]|$)',
    '(^|[\\/])backups([\\/]|$)',
    '(^|[\\/])\.insightface([\\/]|$)',
    '(^|[\\/])test-results([\\/]|$)',
    '(^|[\\/])__pycache__([\\/]|$)',
    '(^|[\\/])\.pytest_cache([\\/]|$)',
    '(^|[\\/])\.ruff_cache([\\/]|$)',
    '(^|[\\/])\.git([\\/]|$)',
    '\.(db|sqlite|sqlite3|sqlite3-wal|sqlite3-shm|onnx|pt|pth|bin|ckpt|safetensors|npy|npz)$',
    '\.(png|jpe?g|webp|bmp|gif)$'
)

function Test-ExcludedRelativePath {
    param([string]$RelPath)
    $Norm = $RelPath -replace '\\', '/'
    foreach ($Pattern in $ExcludedPathPatterns) {
        if ($Norm -match $Pattern) {
            return $true
        }
    }
    return $false
}

$FilesToArchive = New-Object System.Collections.Generic.List[string]

foreach ($FileName in $IncludedRootFiles) {
    $FullPath = Join-Path $RepoRoot $FileName
    if (Test-Path $FullPath -PathType Leaf) {
        $FilesToArchive.Add($FileName)
    }
}

foreach ($DirName in $IncludedDirectories) {
    $DirFullPath = Join-Path $RepoRoot $DirName
    if (-not (Test-Path $DirFullPath -PathType Container)) {
        continue
    }
    Get-ChildItem -Path $DirFullPath -Recurse -File -Force | ForEach-Object {
        $RelPath = ($_.FullName.Substring($RepoRoot.Length).TrimStart('\', '/')) -replace '\\', '/'
        if (-not (Test-ExcludedRelativePath $RelPath)) {
            $FilesToArchive.Add($RelPath)
        }
    }
}

# Include only Programs/sample report PDF and XLSX deliverables (no PNG screenshots or duplicate report PDFs)
$ProgramsDir = Join-Path $RepoRoot "Programs"
if (Test-Path $ProgramsDir -PathType Container) {
    Get-ChildItem -Path $ProgramsDir -File | Where-Object {
        $_.Name -in @("presence-monthly-demo.pdf", "presence-monthly-demo.xlsx")
    } | ForEach-Object {
        $RelPath = "Programs/" + $_.Name
        if (-not (Test-ExcludedRelativePath $RelPath)) {
            $FilesToArchive.Add($RelPath)
        }
    }
}

$Archive = [System.IO.Compression.ZipFile]::Open($ZipPath, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($RelPath in ($FilesToArchive | Sort-Object -Unique)) {
        $SourceFile = Join-Path $RepoRoot ($RelPath -replace '/', '\')
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $Archive,
            $SourceFile,
            $RelPath,
            [System.IO.Compression.CompressionLevel]::Optimal
        ) | Out-Null
    }
}
finally {
    $Archive.Dispose()
}

# Inspect built archive contents and fail loudly if any forbidden entry appears
$InspectionFailures = New-Object System.Collections.Generic.List[string]
$ReadArchive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
try {
    $EntryCount = $ReadArchive.Entries.Count
    Write-Output "Built archive: $ZipPath ($EntryCount files)"
    Write-Output "=== ARCHIVE CONTENTS ==="
    foreach ($Entry in ($ReadArchive.Entries | Sort-Object FullName)) {
        Write-Output "  $($Entry.FullName) ($($Entry.Length) bytes)"
        if (Test-ExcludedRelativePath $Entry.FullName) {
            $InspectionFailures.Add($Entry.FullName)
        }
    }
}
finally {
    $ReadArchive.Dispose()
}

if ($InspectionFailures.Count -gt 0) {
    Remove-Item $ZipPath -Force -ErrorAction SilentlyContinue
    throw "Submission zip inspection FAILED — excluded files detected: $($InspectionFailures -join ', ')"
}

Write-Output "PASS: Submission zip verified clean with zero excluded patterns."
