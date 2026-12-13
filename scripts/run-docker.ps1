Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

function Get-ComposeMappedPort {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Service,
        [Parameter(Mandatory = $true)]
        [int]$ContainerPort
    )

    $raw = docker compose port $Service $ContainerPort
    if (-not $raw) {
        throw "Impossible de recuperer le port publie pour '${Service}:${ContainerPort}'."
    }

    $endpoint = ($raw | Select-Object -Last 1).Trim()
    if ($endpoint -match ':(\d+)\s*$') {
        return [int]$Matches[1]
    }

    throw "Format de port inattendu pour '${Service}:${ContainerPort}': $endpoint"
}

function Wait-HttpReady {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Url,
        [int]$TimeoutSeconds = 60
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec 5
            if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 500) {
                return $true
            }
        } catch {
            Start-Sleep -Seconds 2
            continue
        }

        Start-Sleep -Seconds 2
    }

    return $false
}

Push-Location $projectRoot
try {
    docker compose up -d --build

    $frontendPort = Get-ComposeMappedPort -Service "frontend" -ContainerPort 8501
    $backendPort = Get-ComposeMappedPort -Service "backend-api" -ContainerPort 8000
    $redisPort = Get-ComposeMappedPort -Service "redis" -ContainerPort 6379

    $frontendUrl = "http://127.0.0.1:$frontendPort"
    $backendHealthUrl = "http://127.0.0.1:$backendPort/healthz"
    $redisUrl = "redis://127.0.0.1:$redisPort/0"

    $frontendReady = Wait-HttpReady -Url $frontendUrl
    $backendReady = Wait-HttpReady -Url $backendHealthUrl

    Write-Host ""
    Write-Host "Stack demarree avec des ports hotes aleatoires :" -ForegroundColor Green
    Write-Host "Frontend      $frontendUrl"
    Write-Host "Backend health $backendHealthUrl"
    Write-Host "Redis         $redisUrl"

    if (-not $frontendReady -or -not $backendReady) {
        Write-Warning "Un ou plusieurs services n'ont pas encore repondu a temps. Lance 'docker compose ps' puis 'docker compose logs' si besoin."
    } else {
        Write-Host "Tous les services repondent." -ForegroundColor Green
    }
} finally {
    Pop-Location
}
