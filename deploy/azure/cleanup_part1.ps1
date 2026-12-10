# Phase 0: delete Part I resources that still bill. Part I data is already on your PC.
$Rg = "cloud-project-rg"
Write-Host "1/4 Deleting the old AKS cluster (5 to 10 minutes)..."
az aks delete -g $Rg -n cloud-project-aks --yes
Write-Host "2/4 Deleting the Container App and its environment..."
az containerapp delete -n clip-service-aca -g $Rg --yes
az containerapp env delete -n cloud-project-env -g $Rg --yes
Write-Host "3/4 Deleting the Log Analytics workspace used by Container Apps..."
az monitor log-analytics workspace delete -g $Rg -n workspace-cloudprojectrgZM0j --yes --force
Write-Host "4/4 Resources that still exist:"
az resource list --query "[].{name:name, rg:resourceGroup, type:type}" -o table
Write-Host "Errors saying a resource was not found are fine (it was already deleted)."