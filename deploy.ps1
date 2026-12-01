[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Server,
    [string]$User = 'deploy',
    [string]$AppDir = '/srv/haatly',
    [switch]$Rollback
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Set-Location $PSScriptRoot
$Target = "$User@$Server"

function Invoke-Remote {
    param([string]$Command)
    & ssh $Target $Command
    if ($LASTEXITCODE -ne 0) {
        throw "remote command failed ($LASTEXITCODE): $Command"
    }
}

function Get-RemoteText {
    param([string]$Command)
    $output = & ssh $Target $Command
    if ($LASTEXITCODE -ne 0) {
        return ''
    }
    return ($output -join "`n").Trim()
}

function Start-Release {
    param([string]$Image)
    $compose = "cd $AppDir && HAATLY_IMAGE=$Image docker compose -f compose.prod.yaml --env-file .env"
    Invoke-Remote "$compose up -d --wait --remove-orphans"
    Invoke-Remote "$compose exec -T api python -c `"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready')`""
}

function Switch-Back {
    $previous = Get-RemoteText "cat $AppDir/.previous-image"
    if (-not $previous) {
        throw 'no previous image is recorded; nothing to roll back to'
    }
    Write-Host "Rolling back to $previous"
    Start-Release $previous
    Invoke-Remote "echo $previous > $AppDir/.current-image"
    Write-Host "Rolled back to $previous"
}

if ($Rollback) {
    Switch-Back
    return
}

$dirty = & git status --porcelain
if ($dirty) {
    throw 'commit everything before deploying; the image is tagged with the commit'
}
$sha = (& git rev-parse --short=12 HEAD).Trim()
$image = "haatly:$sha"
& docker build -t $image .
if ($LASTEXITCODE -ne 0) { throw 'docker build failed' }
& docker build -t "haatly-postgres:$sha" docker/postgres
if ($LASTEXITCODE -ne 0) { throw 'postgres image build failed' }

Write-Host "Copying $image to $Server"
& cmd /c "docker save $image haatly-postgres:$sha | ssh $Target docker load"
if ($LASTEXITCODE -ne 0) { throw 'copying the image failed' }
Invoke-Remote "docker tag haatly-postgres:$sha haatly-postgres:prod"

$files = @('compose.prod.yaml', 'docker', 'deploy')
& scp -r @files "${Target}:$AppDir/"
if ($LASTEXITCODE -ne 0) { throw 'copying the compose files failed' }

$current = Get-RemoteText "cat $AppDir/.current-image"
try {
    Start-Release $image
} catch {
    Write-Warning "Release $image failed: $_"
    if ($current) {
        Invoke-Remote "echo $current > $AppDir/.previous-image"
        Switch-Back
    }
    throw
}
if ($current) {
    Invoke-Remote "echo $current > $AppDir/.previous-image"
}
Invoke-Remote "echo $image > $AppDir/.current-image"
Write-Host "Deployed $image. Roll back with: ./deploy.ps1 -Server $Server -Rollback"
