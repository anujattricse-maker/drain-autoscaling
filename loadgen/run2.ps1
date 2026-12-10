# One Part II run: wait for 1 replica, warm up, record replicas, run the seeded load, save logs.
param(
  [Parameter(Mandatory = $true)][ValidateSet("HPA", "DRAIN")][string]$V,
  [Parameter(Mandatory = $true)][ValidateSet("burst", "steady")][string]$P,
  [Parameter(Mandatory = $true)][int]$Seed
)
New-Item -ItemType Directory -Force -Path results2 | Out-Null
$targets = Get-Content results2\targets.json -Raw | ConvertFrom-Json
$target = $targets.$V
$ns = if ($V -eq "HPA") { "hpa-variant" } else { "drain-variant" }
$tag = "${V}_${P}_s${Seed}"
$root = (Get-Location).Path
$repFile = Join-Path $root "results2\${tag}_replicas.csv"
$reqFile = Join-Path $root "results2\${tag}_req.csv"

function Get-Replicas {
  $r = kubectl get deploy clip-service -n $ns -o jsonpath='{.status.replicas}' 2>$null
  if ($LASTEXITCODE -ne 0) { return -1 }
  if ([string]::IsNullOrWhiteSpace($r)) { return 0 }
  return [int]$r
}

Write-Host "[$tag] waiting until $V is back to 1 replica (HPA can need up to 8 minutes)..."
$t0 = Get-Date
while ($true) {
  $n = Get-Replicas
  if ($n -eq 1) { break }
  if (((Get-Date) - $t0).TotalMinutes -gt 15) {
    Write-Host "[$tag] still $n replicas after 15 minutes, skipping this run" -ForegroundColor Red
    exit 1
  }
  Start-Sleep 15
}

Write-Host "[$tag] warm-up request"
$img = (Get-ChildItem coco128\coco128\images\train2017\*.jpg | Select-Object -First 1).FullName
curl.exe -s -o NUL --max-time 90 -F "file=@$img" -F "labels=a person,a car" "$target/predict"
Start-Sleep 20

$job = Start-Job -ArgumentList $ns, $repFile -ScriptBlock {
  param($ns, $f)
  "epoch,replicas,ready" | Out-File -FilePath $f -Encoding ascii
  while ($true) {
    $e = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $o = kubectl get deploy clip-service -n $ns -o jsonpath='{.status.replicas},{.status.readyReplicas}' 2>$null
    $p = "$o".Split(",")
    $a = if ($p.Count -gt 0 -and $p[0]) { $p[0] } else { 0 }
    $b = if ($p.Count -gt 1 -and $p[1]) { $p[1] } else { 0 }
    "$e,$a,$b" | Out-File -FilePath $f -Append -Encoding ascii
    Start-Sleep 3
  }
}

$env:PATTERN = $P
$env:SEED = "$Seed"
$env:REQLOG = $reqFile
Remove-Item Env:DURATION -ErrorAction SilentlyContinue
$start = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
Write-Host "[$tag] load test running for about 11 minutes. No output until it ends."
locust -f loadgen\locustfile.py --host $target --headless --users 1 --spawn-rate 1 --run-time 640s --only-summary --csv "results2\$tag" 2>&1 | Out-File -FilePath "results2\${tag}_locust.log" -Encoding ascii
$end = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()

Stop-Job $job
Remove-Job $job -Force
Remove-Item Env:PATTERN, Env:SEED, Env:REQLOG -ErrorAction SilentlyContinue

if ($V -eq "DRAIN") {
  kubectl logs deploy/drain-dispatcher -n drain-variant --since=15m 2>$null | Out-File "results2\${tag}_drain.log" -Encoding ascii
  curl.exe -s "$target/drain/stats" | Out-File "results2\${tag}_drainstats.json" -Encoding ascii
}
"variant=$V pattern=$P seed=$Seed start_epoch=$start end_epoch=$end" | Out-File "results2\${tag}_meta.txt" -Encoding ascii

$d = Import-Csv $reqFile
$ok = @($d | Where-Object { $_.status -eq "200" }).Count
Write-Host ("[$tag] requests={0} ok={1} failed={2}" -f $d.Count, $ok, ($d.Count - $ok)) -ForegroundColor Green