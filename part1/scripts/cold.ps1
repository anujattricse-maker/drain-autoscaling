param(
  [Parameter(Mandatory=$true)][ValidateSet("B","C")][string]$V,
  [int]$Reps = 5
)

$target = if ($V -eq "B") { "http://135.235.227.230" } else { "https://clip-service-aca.calmsky-1bae03ac.centralindia.azurecontainerapps.io" }
$hostB = "clip-service.keda-variant.svc.cluster.local"
$img = (Get-ChildItem coco128\coco128\images\train2017\*.jpg | Select-Object -First 1).FullName
New-Item -ItemType Directory -Force -Path results | Out-Null
$out = "results\cold_$V.csv"
if (-not (Test-Path $out)) { "rep,epoch,status,connect_s,total_s,waited_min" | Out-File $out -Encoding ascii }

function Get-Replicas {
  param($V)
  if ($V -eq "C") {
    $r = az containerapp revision list -n clip-service-aca -g cloud-project-rg --query "[?properties.active] | [0].properties.replicas" -o tsv 2>$null
  } else {
    $r = kubectl get deployment clip-service -n keda-variant -o jsonpath='{.status.replicas}' 2>$null
  }
  if ($LASTEXITCODE -ne 0) { return -1 }
  if ([string]::IsNullOrWhiteSpace($r)) { return 0 }
  return [int]$r
}

for ($i = 1; $i -le $Reps; $i++) {
  Write-Host "[$V cold $i of $Reps] waiting for 0 replicas (about 5 to 8 minutes) ..."
  $t0 = Get-Date
  $zero = 0
  while ($zero -lt 2) {
    $n = Get-Replicas $V
    if ($n -eq 0) { $zero++ } else { $zero = 0 }
    if (((Get-Date) - $t0).TotalMinutes -gt 25) { Write-Host "Timeout waiting for zero replicas"; break }
    Start-Sleep 10
  }
  if ($zero -lt 2) { continue }
  Start-Sleep 15
  $waited = [math]::Round(((Get-Date) - $t0).TotalMinutes, 1)
  $hdr = @()
  if ($V -eq "B") { $hdr = @("-H", "Host: $hostB") }
  $epoch = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
  $res = curl.exe -s -o NUL --max-time 120 -w "%{http_code},%{time_connect},%{time_total}" @hdr -F "file=@$img" -F "labels=a person,a car" "$target/predict"
  "$i,$epoch,$res,$waited" | Out-File $out -Append -Encoding ascii
  Write-Host "[$V cold $i] status,connect,total = $res"
}
