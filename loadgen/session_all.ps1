# Phase 7.4: all Part II runs. HPA and DRAIN alternate and share the seed within each pair.
param([switch]$WithSteady)
$runs = @(
  @("HPA", "burst", 11), @("DRAIN", "burst", 11),
  @("HPA", "burst", 22), @("DRAIN", "burst", 22),
  @("HPA", "burst", 33), @("DRAIN", "burst", 33)
)
if ($WithSteady) {
  $runs += , @("HPA", "steady", 44)
  $runs += , @("DRAIN", "steady", 44)
}
$t0 = Get-Date
foreach ($r in $runs) {
  & "$PSScriptRoot\run2.ps1" -V $r[0] -P $r[1] -Seed $r[2]
  Write-Host ("Elapsed {0:N2} h since the first run" -f ((Get-Date) - $t0).TotalHours)
}
Write-Host "All runs finished. Now run: powershell -ExecutionPolicy Bypass -File deploy\azure\session_down.ps1" -ForegroundColor Yellow