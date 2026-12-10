# Phase 7.2: create the AKS cluster. BILLING STARTS HERE (about USD 0.36 per hour).
param([string]$Rg = "cloud-project-rg", [string]$Name = "drain-aks", [string]$Loc = "centralindia",
      [string]$Size = "Standard_B2s_v2")
New-Item -ItemType Directory -Force -Path results2 | Out-Null
az account show --query "{subscription:name, state:state}" -o table
az group create -n $Rg -l $Loc -o none
Write-Host "Creating cluster $Name with 3 x $Size (5 to 10 minutes)..."
az aks create -g $Rg -n $Name -l $Loc --node-count 3 --node-vm-size $Size --node-osdisk-size 64 `
  --tier free --generate-ssh-keys -o none
if ($LASTEXITCODE -ne 0) {
  Write-Host "Cluster creation failed. Run deploy\azure\session_down.ps1 to remove anything partly created." -ForegroundColor Red
  exit 1
}
"start=$((Get-Date).ToString('o'))" | Out-File -Encoding ascii results2\session_start.txt
az aks get-credentials -g $Rg -n $Name --overwrite-existing
kubectl get nodes -o wide
Write-Host "Cluster is up. Next: deploy\azure\deploy_variants.ps1" -ForegroundColor Green