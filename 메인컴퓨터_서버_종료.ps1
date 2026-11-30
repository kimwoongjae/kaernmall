param(
    [Parameter(Mandatory = $true)]
    [string]$ManagerScript
)

$ErrorActionPreference = "Stop"
$managerFullPath = [System.IO.Path]::GetFullPath($ManagerScript)
$runtimeDirectory = Join-Path $env:LOCALAPPDATA "KaeruMallWarehouse"
$stopRequest = Join-Path $runtimeDirectory "stop.request"
$publicUrlFile = Join-Path $PSScriptRoot "public_url.txt"

New-Item -ItemType Directory -Path $runtimeDirectory -Force | Out-Null

function Find-KaeruMallManager {
    @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -match '^(python|pythonw|py)\.exe$' -and
        $_.CommandLine -and
        $_.CommandLine.IndexOf($managerFullPath, [System.StringComparison]::OrdinalIgnoreCase) -ge 0
    })
}

$managers = Find-KaeruMallManager
if ($managers.Count -eq 0) {
    Remove-Item -LiteralPath $stopRequest -Force -ErrorAction SilentlyContinue
    [System.IO.File]::WriteAllText($publicUrlFile, "")
    Write-Host "카에루몰 서버가 이미 종료되어 있습니다."
    exit 0
}

Set-Content -LiteralPath $stopRequest -Value "stop" -Encoding ASCII
Write-Host "서버와 Cloudflare 터널에 정상 종료를 요청했습니다."

for ($second = 0; $second -lt 25; $second++) {
    Start-Sleep -Seconds 1
    $managers = Find-KaeruMallManager
    if ($managers.Count -eq 0) { break }
}

if ($managers.Count -gt 0) {
    Write-Host "응답을 기다린 뒤에도 실행 중이라 서버 프로세스 트리를 종료합니다."
    foreach ($process in $managers) {
        & taskkill.exe /PID $process.ProcessId /T /F | Out-Null
    }
    Start-Sleep -Seconds 2
}

 [System.IO.File]::WriteAllText($publicUrlFile, "")
Remove-Item -LiteralPath $stopRequest -Force -ErrorAction SilentlyContinue
Write-Host "카에루몰 서버와 Cloudflare 터널을 종료했습니다."
