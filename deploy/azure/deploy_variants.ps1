# Phase 7.3: deploy the HPA variant and the DRAIN variant, then smoke-test both.
New-Item -ItemType Directory -Force -Path results2 | Out-Null
kubectl apply -f deploy\k8s\hpa.yaml
kubectl apply -f deploy\k8s\drain.yaml
kubectl create configmap drain-code --from-file=drain.py=drain\drain.py -n drain-variant --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f deploy\k8s\drain-dispatcher.yaml
Write-Host "Waiting for pods. The first image pull takes 2 to 5 minutes..."
kubectl rollout status deploy/clip-service -n hpa-variant --timeout=900s
kubectl rollout status deploy/clip-service -n drain-variant --timeout=900s
kubectl rollout status deploy/drain-dispatcher -n drain-variant --timeout=600s

function Get-Ip($ns, $svc) {
  for ($i = 0; $i -lt 60; $i++) {
    $ip = kubectl get svc $svc -n $ns -o jsonpath='{.status.loadBalancer.ingress[0].ip}'
    if ($ip) { return $ip }
    Start-Sleep 5
  }
  Write-Host "No public IP for $ns/$svc after 5 minutes" -ForegroundColor Red
  exit 1
}
$hpa = Get-Ip "hpa-variant" "clip-service"
$drain = Get-Ip "drain-variant" "drain-lb"
@{ HPA = "http://$hpa"; DRAIN = "http://$drain" } | ConvertTo-Json | Out-File -Encoding ascii results2\targets.json
Get-Content results2\targets.json
Write-Host "Smoke test HPA:"
python loadgen\smoke.py "http://$hpa" 8
Write-Host "Smoke test DRAIN:"
python loadgen\smoke.py "http://$drain" 8
Write-Host "If both show status=200, run loadgen\session_all.ps1" -ForegroundColor Green