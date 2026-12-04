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
$SshOptions = @('-o', 'StrictHostKeyChecking=accept-new', '-o', 'ServerAliveInterval=30')
$Platform = 'linux/amd64'

function Invoke-Remote {
    param([string]$Command)
    & ssh @SshOptions $Target $Command
    if ($LASTEXITCODE -ne 0) {
        throw "remote command failed ($LASTEXITCODE): $Command"
    }
}

function Get-RemoteText {
    param([string]$Command)
    $output = & ssh @SshOptions $Target "$Command 2>/dev/null"
    if ($LASTEXITCODE -ne 0) {
        return ''
    }
    return ($output -join "`n").Trim()
}

function Assert-ServerReady {
    $missing = Get-RemoteText "test -f $AppDir/.env && docker info >/dev/null && echo ok"
    if ($missing -ne 'ok') {
        throw "the server needs $AppDir/.env and a working 'docker' for $User (run deploy/bootstrap.sh first)"
    }
}

function Get-LocalImageId {
    param([string]$Name)
    return (& docker image inspect --format '{{.Id}}' $Name).Trim()
}

function Send-Image {
    param([string]$Name)
    Write-Host "Copying $Name to $Server"
    $ssh = "ssh " + ($SshOptions -join ' ') + " $Target docker load"
    & cmd /c "docker save $Name | $ssh"
    if ($LASTEXITCODE -ne 0) { throw "copying $Name failed" }
}

function Send-PostgresImage {
    param([string]$Name)
    $local = Get-LocalImageId $Name
    $remote = Get-RemoteText "docker image inspect --format '{{.Id}}' haatly-postgres:prod"
    if ($remote -ne $local) {
        Send-Image $Name
        Invoke-Remote "docker tag $Name haatly-postgres:prod"
    } else {
        Write-Host 'The server already has this Postgres image; not copying it again'
    }
}

function Start-Release {
    param([string]$Image)
    $caddySha = "`$(sha256sum docker/caddy/prod/Caddyfile | cut -c1-16)"
    $compose = "cd $AppDir && HAATLY_IMAGE=$Image HAATLY_CADDYFILE_SHA=$caddySha docker compose -f compose.prod.yaml --env-file .env"
    Invoke-Remote "$compose up -d --wait --remove-orphans"
    Invoke-Remote "$compose exec -T api python -c `"import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready')`""
    Assert-FormsAccepted
    Invoke-Remote "docker tag $Image haatly:prod"
}

function Assert-FormsAccepted {
    $domain = Get-RemoteText "sed -n 's/^HAATLY_DOMAIN=//p' $AppDir/.env | tr -d '\r\042\047'"
    if (-not $domain) { $domain = $Server }
    $site = "https://$domain"
    $served = Invoke-WebRequest -Uri "$site/register" -UseBasicParsing -MaximumRedirection 0 -SkipHttpErrorCheck
    $policy = "$($served.Headers['Referrer-Policy'])"
    if ($policy -ne 'same-origin') {
        throw "the live site sends Referrer-Policy '$policy', not 'same-origin'; browsers would post forms with Origin: null"
    }
    $posted = Invoke-WebRequest -Uri "$site/register" -Method Post -UseBasicParsing -MaximumRedirection 0 -SkipHttpErrorCheck `
        -Headers @{ Origin = $site; Referer = "$site/register" } `
        -ContentType 'application/x-www-form-urlencoded' -Body 'email=&password='
    if ($posted.StatusCode -eq 403) {
        throw "a same-origin form post to $site/register was refused with 403: $($posted.Content)"
    }
    Write-Host "Smoke check passed: $site sends Referrer-Policy same-origin and accepts same-origin form posts"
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

function Remove-OldImages {
    param([string]$Keep, [string]$Also)
    $keepers = @('haatly:prod', $Keep, $Also) | Where-Object { $_ } | ForEach-Object { "-e $_" }
    Invoke-Remote ("docker images --format '{{.Repository}}:{{.Tag}}' haatly | grep -vxF " + ($keepers -join ' ') + " | xargs -r docker rmi >/dev/null 2>&1 || true")
    Invoke-Remote "docker images --format '{{.Repository}}:{{.Tag}}' haatly-postgres | grep -vxF -e haatly-postgres:prod | xargs -r docker rmi >/dev/null 2>&1 || true"
}

Assert-ServerReady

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
& docker build --platform $Platform -t $image .
if ($LASTEXITCODE -ne 0) { throw 'docker build failed' }
& docker build --platform $Platform -t "haatly-postgres:$sha" docker/postgres
if ($LASTEXITCODE -ne 0) { throw 'postgres image build failed' }

Send-Image $image
Send-PostgresImage "haatly-postgres:$sha"

$files = @('compose.prod.yaml', 'docker', 'deploy')
& scp @SshOptions -r @files "${Target}:$AppDir/"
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
Remove-OldImages $image $current
Write-Host "Deployed $image. Roll back with: ./deploy.ps1 -Server $Server -Rollback"
