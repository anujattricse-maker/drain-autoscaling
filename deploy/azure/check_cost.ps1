# Shows everything that exists in the subscription. Anything listed can cost money.
az resource list --query "[].{name:name, rg:resourceGroup, type:type}" -o table
$aks = az aks list --query "[].name" -o tsv
if ($aks) {
  Write-Host "WARNING: an AKS cluster exists: $aks" -ForegroundColor Yellow
  Write-Host "Delete it with deploy\azure\session_down.ps1 -Name $aks"
} else {
  Write-Host "No AKS cluster exists. Good." -ForegroundColor Green
}
Write-Host "Exact spend appears after 8 to 24 h in the portal: Cost Management > Cost analysis."