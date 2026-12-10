param(
  [Parameter(Mandatory=$true)][ValidateSet("A","B","C")][string]$V,
  [Parameter(Mandatory=$true)][ValidateSet("burst","steady")][string]$P,
  [Parameter(Mandatory=$true)][int]$Rep
)

$hosts = @{ A = "http://4.187.247.18"; B = "http://135.235.227.230"; C = "https://clip-service-aca.calmsky-1bae03ac.centralindia.azurecontainerapps.io" }
$nsmap = @{ A = "hpa-variant"; B = "keda-variant" }
$hostB = "clip-service.keda-variant.svc.cluster.local"
$tag = "${V}_${P}_r${Rep}"
New-Item -ItemType Directory -Force -Path results | Out-Null
$root = (Get-Location).Path
$repFile = Join-Path $root "results\${tag}_replicas.csv"
$reqFile = Join-Path $root "results\${tag}_req.csv"
$target = $hosts[$V]

function Get-Replicas {
  param($V)
  if ($V -eq "C") {
    $r = az containerapp revision list -n clip-service-aca -g cloud-project-rg --query "[?properties.active] | [0].properties.replicas" -o tsv 2>$null
  } else {
    $ns = $nsmap[$V]
    $r = kubectl get deployment clip-service -n $ns -o jsonpath='{.status.replicas}' 2>$null
  }
  if ($LASTEXITCODE -ne 0) { return -1 }
  if ([string]::IsNullOrWhiteSpace($r)) { return 0 }
  return [int]$r
}

function Pct {
  param($arr, $p)
  $a = @($arr)
  if ($a.Count -eq 0) { return "n/a" }
  $s = $a | Sort-Object
  $i = [math]::Min($s.Count - 1, [math]::Floor($p * $s.Count))
  return $s[$i]
}

Write-Host "[$tag] waiting for scale-down to 1 replica or fewer ..."
$t0 = Get-Date
while ($true) {
  $n = Get-Replicas $V
  if ($n -ge 0 -and $n -le 1) { break }
  if (((Get-Date) - $t0).TotalMinutes -gt 15) { Write-Host "Timeout waiting for scale-down"; exit 1 }
  Start-Sleep 15
}

Write-Host "[$tag] warm-up request"
$img = (Get-ChildItem coco128\coco128\images\train2017\*.jpg | Select-Object -First 1).FullName
$hdr = @()
if ($V -eq "B") { $hdr = @("-H", "Host: $hostB") }
curl.exe -s -o NUL --max-time 90 @hdr -F "file=@$img" -F "labels=a person,a car" "$target/predict"

$okc = 0
$t0 = Get-Date
while ($okc -lt 2) {
  $n = Get-Replicas $V
  if ($n -eq 1) { $okc++ } else { $okc = 0 }
  if (((Get-Date) - $t0).TotalMinutes -gt 10) { Write-Host "Timeout waiting for 1 replica"; exit 1 }
  Start-Sleep 5
}
Start-Sleep 20

$job = Start-Job -ArgumentList $V, $repFile, $nsmap[$V] -ScriptBlock {
  param($V, $f, $ns)
  "epoch,replicas,ready" | Out-File -FilePath $f -Encoding ascii
  while ($true) {
    $e = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    if ($V -eq "C") {
      $r = az containerapp revision list -n clip-service-aca -g cloud-project-rg --query "[?properties.active] | [0].properties.replicas" -o tsv 2>$null
      $a = $r; $b = $r
    } else {
      $o = kubectl get deployment clip-service -n $ns -o jsonpath='{.status.replicas},{.status.readyReplicas}' 2>$null
      $p = "$o".Split(",")
      $a = $p[0]; $b = $p[1]
    }
    if (-not $a) { $a = 0 }
    if (-not $b) { $b = 0 }
    "$e,$a,$b" | Out-File -FilePath $f -Append -Encoding ascii
    Start-Sleep 3
  }
}

$env:PATTERN = $P
$env:REQLOG = $reqFile
if ($V -eq "B") { $env:KEDA_HOST_HEADER = $hostB } else { Remove-Item Env:KEDA_HOST_HEADER -ErrorAction SilentlyContinue }
$start = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
Write-Host "[$tag] load test running, about 11 minutes. No output is expected until it ends."
locust -f locustfile_paper.py --host $target --headless --users 1 --spawn-rate 1 --run-time 640s --only-summary --csv="results\$tag" 2>&1 | Out-File -FilePath "results\${tag}_locust.log" -Encoding ascii
$end = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()

Stop-Job $job
Remove-Job $job -Force
Remove-Item Env:PATTERN, Env:REQLOG -ErrorAction SilentlyContinue
"variant=$V pattern=$P rep=$Rep start_epoch=$start end_epoch=$end" | Out-File "results\${tag}_meta.txt" -Encoding ascii

$d = Import-Csv $reqFile
$good = @($d | Where-Object { $_.status -eq "200" })
Write-Host ""
Write-Host "=== $tag ==="
Write-Host ("requests={0} failed={1}" -f $d.Count, ($d.Count - $good.Count))
$d | Group-Object phase | ForEach-Object {
  $g = @($_.Group)
  $gl = @($g | Where-Object { $_.status -eq "200" } | ForEach-Object { [double]$_.latency_ms })
  "{0,-7} n={1,5} fail={2,4} p50={3,6} p95={4,6} p99={5,6}" -f $_.Name, $g.Count, ($g.Count - $gl.Count), (Pct $gl 0.5), (Pct $gl 0.95), (Pct $gl 0.99)
}
$maxrep = (Import-Csv $repFile | Measure-Object -Property replicas -Maximum).Maximum
Write-Host "max replicas seen: $maxrep"
Write-Host "files saved in the results folder"
