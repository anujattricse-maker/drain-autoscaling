# Phase 7.5: save cluster state and DELETE the cluster. Always run this at the end of a session.
param([string]$Rg = "cloud-project-rg", [string]$Name = "drain-aks")
New-Item -ItemType Directory -Force -Path results2 | Out-Null
kubectl get deploy,svc,hpa -A -o wide 2>$null | Out-File results2\cluster_state.txt -Encoding ascii
kubectl get events -A --sort-by=.lastTimestamp 2>$null | Out-File results2\events.txt -Encoding ascii
Write-Host "Deleting cluster $Name (about 5 minutes)..."
az aks delete -g $Rg -n $Name --yes
az resource list --query "[].{name:name, rg:resourceGroup, type:type}" -o table
$s = Get-Content results2\session_start.txt -ErrorAction SilentlyContinue
if ($s) {
  $start = [datetime]::Parse($s.Split("=", 2)[1])
  $h = ((Get-Date) - $start).TotalHours
  "end=$((Get-Date).ToString('o')) hours=$([math]::Round($h,2))" | Out-File -Append -Encoding ascii results2\session_start.txt
  Write-Host ("Session length {0:N2} h, estimated cost about USD {1:N2}" -f $h, (0.36 * $h))
}