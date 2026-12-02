$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$source = Join-Path $repoRoot 'data/osrm/kyrgyzstan-latest.osm.pbf'
$dataDir = Join-Path $repoRoot 'data/osrm-foot'
$pbf = Join-Path $dataDir 'kyrgyzstan-foot.osm.pbf'
$graph = Join-Path $dataDir 'kyrgyzstan-foot.osrm.hsgr'
$footMetadata = Join-Path $dataDir 'source.json'
$image = 'ghcr.io/project-osrm/osrm-backend:v5.27.1'

if (-not (Test-Path -LiteralPath $source)) {
    throw 'Prepare the car graph first; source PBF is missing from data/osrm.'
}
$sourceHash = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash
if ((Test-Path -LiteralPath $graph) -and (Test-Path -LiteralPath $footMetadata)) {
    $prepared = Get-Content -LiteralPath $footMetadata -Raw | ConvertFrom-Json
    if ($prepared.source_sha256 -eq $sourceHash.ToLowerInvariant()) {
        Write-Output 'Foot graph already prepared from the matching PBF; no files changed.'
        exit 0
    }
    throw 'Foot graph belongs to another PBF. Back up data/osrm-foot outside Git, then prepare a fresh graph.'
}
New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
if (-not (Test-Path -LiteralPath $pbf)) {
    Copy-Item -LiteralPath $source -Destination $pbf
}
$copiedHash = (Get-FileHash -LiteralPath $pbf -Algorithm SHA256).Hash
if ($sourceHash -ne $copiedHash) {
    throw 'Foot PBF differs from car PBF; inspect data/osrm-foot before retrying.'
}

docker run --rm -v "${dataDir}:/data" $image osrm-extract -p /opt/foot.lua /data/kyrgyzstan-foot.osm.pbf
if ($LASTEXITCODE -ne 0) { throw "Foot osrm-extract failed with exit code $LASTEXITCODE" }
docker run --rm -v "${dataDir}:/data" $image osrm-contract /data/kyrgyzstan-foot.osrm
if ($LASTEXITCODE -ne 0) { throw "Foot osrm-contract failed with exit code $LASTEXITCODE" }

$carMetadata = Get-Content -LiteralPath (Join-Path $repoRoot 'data/osrm/source.json') -Raw | ConvertFrom-Json
$metadata = [ordered]@{
    source_pbf = 'data/osrm/kyrgyzstan-latest.osm.pbf'
    source_url = $carMetadata.source_url
    source_downloaded_at_utc = $carMetadata.downloaded_at_utc
    osm_data_timestamp = $carMetadata.osm_data_timestamp
    source_sha256 = $sourceHash.ToLowerInvariant()
    prepared_at_utc = (Get-Date).ToUniversalTime().ToString('o')
    osrm_image = $image
    profile = '/opt/foot.lua'
    algorithm = 'ch'
}
$metadata | ConvertTo-Json | Set-Content -LiteralPath $footMetadata -Encoding UTF8
Write-Output 'Foot graph prepared. Run: docker compose up --build -d'
