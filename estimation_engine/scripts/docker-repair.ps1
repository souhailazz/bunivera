param(
    [switch]$SkipCompose
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot

function Clear-DockerOverride {
    $names = @("DOCKER_API_VERSION", "DOCKER_CONTEXT")
    foreach ($name in $names) {
        Remove-Item "Env:$name" -ErrorAction SilentlyContinue
        [Environment]::SetEnvironmentVariable($name, $null, "User")
    }
}

function Wait-DockerReady {
    param([int]$TimeoutSeconds = 180)

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        try {
            docker version *> $null
            return
        }
        catch {
            Start-Sleep -Seconds 5
        }
    } while ((Get-Date) -lt $deadline)

    throw "Docker did not become ready within $TimeoutSeconds seconds."
}

Write-Host "Clearing Docker CLI overrides..."
Clear-DockerOverride

Write-Host "Stopping Docker Desktop..."
docker desktop stop | Out-Host

Start-Sleep -Seconds 15

Write-Host "Stopping WSL..."
wsl --shutdown

Start-Sleep -Seconds 10

Write-Host "Starting Docker Desktop..."
docker desktop start | Out-Host

Write-Host "Waiting for Docker engine..."
Wait-DockerReady

docker context show | Out-Host
docker version | Out-Host

if (-not $SkipCompose) {
    Write-Host "Starting estimation engine..."
    docker compose --project-directory $ProjectRoot up -d | Out-Host
    docker compose --project-directory $ProjectRoot ps | Out-Host
}
