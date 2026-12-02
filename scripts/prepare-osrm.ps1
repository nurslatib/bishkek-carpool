param([switch]$Refresh)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$dataDir = Join-Path $repoRoot 'data/osrm'
$pbf = Join-Path $dataDir 'kyrgyzstan-latest.osm.pbf'
$graph = Join-Path $dataDir 'kyrgyzstan-latest.osrm.hsgr'
$sourceUrl = 'https://download.geofabrik.de/asia/kyrgyzstan-latest.osm.pbf'
$image = 'ghcr.io/project-osrm/osrm-backend:v5.27.1'

New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
if (Test-Path -LiteralPath $graph) {
    throw 'OSRM graph already exists. Stop services and move data/osrm aside before rebuilding.'
}
if ($Refresh -or -not (Test-Path -LiteralPath $pbf)) {
    $partial = Join-Path $dataDir 'kyrgyzstan-latest.osm.pbf.partial'
    if (Test-Path -LiteralPath $partial) {
        throw 'Partial download exists. Inspect/remove only that .partial file before retrying.'
    }
    curl.exe --fail --location --retry 3 --output $partial $sourceUrl
    if ($LASTEXITCODE -ne 0) { throw "Download failed with curl exit code $LASTEXITCODE" }
    Move-Item -LiteralPath $partial -Destination $pbf -Force
    $metadata = [ordered]@{
        source_url = $sourceUrl
        downloaded_at_utc = (Get-Date).ToUniversalTime().ToString('o')
        bytes = (Get-Item -LiteralPath $pbf).Length
        sha256 = (Get-FileHash -LiteralPath $pbf -Algorithm SHA256).Hash.ToLowerInvariant()
        osm_data_timestamp = 'Check Geofabrik region page; not inferred from filename'
        osrm_image = $image
        profile = '/opt/car.lua'
        algorithm = 'ch'
    }
    $metadata | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $dataDir 'source.json') -Encoding UTF8
}

docker run --rm -v "${dataDir}:/data" $image osrm-extract -p /opt/car.lua /data/kyrgyzstan-latest.osm.pbf
if ($LASTEXITCODE -ne 0) { throw "osrm-extract failed with exit code $LASTEXITCODE" }
docker run --rm -v "${dataDir}:/data" $image osrm-contract /data/kyrgyzstan-latest.osrm
if ($LASTEXITCODE -ne 0) { throw "osrm-contract failed with exit code $LASTEXITCODE" }
Write-Output 'Graph prepared. Run: docker compose up --build -d'
