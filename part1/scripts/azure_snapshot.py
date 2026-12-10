"""
azure_snapshot.py
Read-only snapshot of the Azure side of the study: resources that still exist (and may bill),
AKS and Container Apps configuration, budgets, spend so far, and current list prices.
It never creates, starts, stops, scales or deletes anything. All calls are free.

Usage from the project root, after `az login`:
    python azure_snapshot.py               # works while the AKS cluster is stopped
    python azure_snapshot.py --kubectl     # adds in-cluster config; only if the cluster is ALREADY running
Options: --rg cloud-project-rg --app clip-service-aca --region centralindia --since YYYY-MM-DD
Writes bundle_out/bundle_5_azure.txt
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from collections import defaultdict

OUT = "bundle_out"
GUID = re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b")
SECRET = re.compile(r"(?i)\b(password|passwd|secret|accountkey|sharedaccesskey|apikey|api_key|token|sig)(\s*[:=]\s*)(\S+)")
LINES = []


def out(s=""):
    s = GUID.sub("<GUID>", str(s))
    LINES.append(SECRET.sub(lambda m: m.group(1) + m.group(2) + "<REDACTED>", s))


def sh(cmd, timeout=180, cap=25_000):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"<<timed out after {timeout} s>>", False
    txt = (r.stdout or "").strip()
    if len(txt) > cap:
        txt = txt[:cap] + f"\n<<truncated, {len(txt) - cap} more characters>>"
    if r.returncode != 0:
        txt += f"\n<<exit {r.returncode}: {(r.stderr or '').strip()[:800]}>>"
    return txt, r.returncode == 0


def section(title, cmd, timeout=180):
    txt, _ = sh(cmd, timeout)
    out(f"\n===== {title} =====\n$ {cmd}\n{txt}")


def sh_json(cmd, timeout=180):
    txt, ok = sh(cmd, timeout, cap=10**9)
    if not ok:
        out(f"<<command failed: {cmd}\n{txt[-800:]}>>")
        return None
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        out(f"<<not JSON: {cmd}>>")
        return None


def prices(flt, pages=12):
    url = "https://prices.azure.com/api/retail/prices?$filter=" + urllib.parse.quote(flt)
    items = []
    try:
        for _ in range(pages):
            with urllib.request.urlopen(url, timeout=60) as r:
                data = json.load(r)
            items += data.get("Items", [])
            url = data.get("NextPageLink")
            if not url:
                break
    except Exception as e:
        out(f"    <<price query failed: {e!r}>>")
    return items


def show_prices(title, flt, keep=lambda it: True, limit=40):
    out(f"\n--- {title}\n    filter: {flt}")
    rows = [it for it in prices(flt) if keep(it)]
    for it in rows[:limit]:
        out(f"    {it.get('productName')} | {it.get('skuName')} | {it.get('meterName')} | "
            f"{it.get('retailPrice')} {it.get('currencyCode')} per {it.get('unitOfMeasure')} | "
            f"{it.get('type')} | from {str(it.get('effectiveStartDate', ''))[:10]}")
    if len(rows) > limit:
        out(f"    ... {len(rows) - limit} more rows")
    if not rows:
        out("    (no rows)")


def aks_section(rg):
    clusters = sh_json(f"az aks list -g {rg} -o json") or []
    for c in clusters:
        pools = []
        for p in c.get("agentPoolProfiles", []) or []:
            d = {k: p.get(k) for k in ("name", "vmSize", "count", "minCount", "maxCount", "enableAutoScaling",
                                       "mode", "osDiskSizeGb", "osDiskType", "osSku", "maxPods")}
            d["power"] = (p.get("powerState") or {}).get("code")
            pools.append(d)
        net = c.get("networkProfile") or {}
        info = {"name": c.get("name"), "kubernetesVersion": c.get("kubernetesVersion"),
                "power": (c.get("powerState") or {}).get("code"), "tier": (c.get("sku") or {}).get("tier"),
                "nodeResourceGroup": c.get("nodeResourceGroup"),
                "network": {k: net.get(k) for k in ("networkPlugin", "networkPolicy", "loadBalancerSku", "outboundType")},
                "addons": list((c.get("addonProfiles") or {}).keys()),
                "workloadAutoScalerProfile": c.get("workloadAutoScalerProfile"),
                "autoScalerProfile": c.get("autoScalerProfile"), "pools": pools}
        out(f"\n===== AKS cluster {c.get('name')} =====\n" + json.dumps(info, indent=1))
        nrg = c.get("nodeResourceGroup")
        if nrg:
            section(f"node RG {nrg}: resources",
                    f'az resource list -g {nrg} --query "[].{{name:name, type:type, sku:sku.name}}" -o table')
            section(f"node RG {nrg}: scale sets",
                    f'az vmss list -g {nrg} --query "[].{{name:name, sku:sku.name, capacity:sku.capacity, '
                    f'osDiskGB:virtualMachineProfile.storageProfile.osDisk.diskSizeGb, '
                    f'osDiskType:virtualMachineProfile.storageProfile.osDisk.managedDisk.storageAccountType, '
                    f'ephemeral:virtualMachineProfile.storageProfile.osDisk.diffDiskSettings.option}}" -o table')
            section(f"node RG {nrg}: public IPs",
                    f'az network public-ip list -g {nrg} --query "[].{{name:name, ip:ipAddress, sku:sku.name}}" -o table')
            section(f"node RG {nrg}: managed disks",
                    f'az disk list -g {nrg} --query "[].{{name:name, sku:sku.name, sizeGB:diskSizeGb, state:diskState}}" -o table')
    return clusters


def aca_section(rg, app):
    a = sh_json(f"az containerapp show -n {app} -g {rg} -o json")
    if a:
        p = a.get("properties", {}) or {}
        cfg = p.get("configuration") or {}
        tmpl = p.get("template") or {}
        for ctr in tmpl.get("containers", []) or []:
            for e in ctr.get("env", []) or []:
                if "value" in e:
                    e["value"] = "<omitted>"
        keep = {"provisioningState": p.get("provisioningState"), "workloadProfileName": p.get("workloadProfileName"),
                "activeRevisionsMode": cfg.get("activeRevisionsMode"), "ingress": cfg.get("ingress"),
                "template (containers, resources, probes, scale rules)": tmpl,
                "environment": str(p.get("managedEnvironmentId") or p.get("environmentId") or "").split("/")[-1]}
        out("\n===== Container App configuration =====\n" + json.dumps(keep, indent=1))
    section("Container App revisions",
            f'az containerapp revision list -n {app} -g {rg} --query "[].{{name:name, active:properties.active, '
            f'replicas:properties.replicas, created:properties.createdTime, traffic:properties.trafficWeight}}" -o table')
    section("Container Apps environments",
            f'az containerapp env list -g {rg} --query "[].{{name:name, location:location, '
            f'profiles:properties.workloadProfiles, logs:properties.appLogsConfiguration.destination}}" -o json')


def spend_section(since, until):
    out(f"\n===== Spend {since} to {until} (pretax, before credits) =====")
    usage = sh_json(f"az consumption usage list --start-date {since} --end-date {until} "
                    f"--include-meter-details -o json", 900)
    if not usage:
        out("Usage API returned nothing. Please add the portal's Cost Management 'Accumulated cost' "
            "and the remaining credit to notes.txt.")
        return
    by_meter, by_day, by_res, cur = defaultdict(float), defaultdict(float), defaultdict(float), "?"
    for u in usage:
        try:
            c = float(u.get("pretaxCost") or 0)
        except (TypeError, ValueError):
            c = 0.0
        cur = u.get("currency") or cur
        md = u.get("meterDetails") or {}
        by_meter[f"{md.get('meterCategory')} | {md.get('meterSubCategory')} | {md.get('meterName')}"] += c
        by_day[str(u.get("usageStart") or "")[:10]] += c
        by_res[str(u.get("instanceName") or "?").split("/")[-1]] += c
    out(f"TOTAL {sum(by_day.values()):.4f} {cur} over {len(usage)} usage rows")
    out("-- by meter")
    for k, v in sorted(by_meter.items(), key=lambda kv: -kv[1]):
        if v >= 0.0005:
            out(f"  {v:9.4f}  {k}")
    out("-- by day")
    for k in sorted(by_day):
        out(f"  {k}  {by_day[k]:.4f}")
    out("-- by resource (top 25)")
    for k, v in sorted(by_res.items(), key=lambda kv: -kv[1])[:25]:
        out(f"  {v:9.4f}  {k}")


def price_section(clusters, region):
    out("\n===== Retail list prices (pay-as-you-go, prices.azure.com) =====")
    skus = sorted({p.get("vmSize") for c in clusters for p in (c.get("agentPoolProfiles") or []) if p.get("vmSize")})
    for sku in skus or ["Standard_B2s_v2"]:
        show_prices(f"VM {sku} (Linux)",
                    f"serviceName eq 'Virtual Machines' and armRegionName eq '{region}' and "
                    f"armSkuName eq '{sku}' and priceType eq 'Consumption'",
                    keep=lambda it: "Windows" not in (it.get("productName") or "")
                    and "Spot" not in (it.get("skuName") or "") and "Low Priority" not in (it.get("skuName") or ""))
    show_prices("Azure Container Apps", f"serviceName eq 'Azure Container Apps' and armRegionName eq '{region}'")
    show_prices("Azure Kubernetes Service", f"serviceName eq 'Azure Kubernetes Service' and armRegionName eq '{region}'")
    show_prices("Load Balancer", f"serviceName eq 'Load Balancer' and armRegionName eq '{region}'")
    show_prices("Public IP addresses", f"serviceName eq 'Virtual Network' and armRegionName eq '{region}'",
                keep=lambda it: "IP" in (it.get("productName") or "") + (it.get("meterName") or ""))
    show_prices("Log Analytics", f"serviceName eq 'Log Analytics' and armRegionName eq '{region}'")
    show_prices("Managed disks (small OS-disk sizes)",
                f"serviceName eq 'Storage' and armRegionName eq '{region}' and contains(productName, 'Managed Disks')",
                keep=lambda it: (it.get("skuName") or "").split(" ")[0] in
                {"P4", "P6", "P10", "E4", "E6", "E10", "S4", "S6", "S10"}, limit=30)


K8S = [
    ("context", "kubectl config current-context"),
    ("versions", "kubectl version -o yaml"),
    ("nodes", "kubectl get nodes -o wide"),
    ("node allocatable", "kubectl get nodes -o custom-columns=NAME:.metadata.name,CPU:.status.allocatable.cpu,MEM:.status.allocatable.memory"),
    ("all deployments", "kubectl get deploy -A -o wide"),
    ("variant A deployment", "kubectl get deploy clip-service -n hpa-variant -o yaml"),
    ("variant B deployment", "kubectl get deploy clip-service -n keda-variant -o yaml"),
    ("HPAs (incl. KEDA-generated)", "kubectl get hpa -A -o yaml"),
    ("HTTPScaledObjects", "kubectl get httpscaledobjects -A -o yaml"),
    ("ScaledObjects", "kubectl get scaledobjects -A -o yaml"),
    ("services", "kubectl get svc -A -o wide"),
    ("KEDA namespace deployments", "kubectl get deploy -n keda -o yaml"),
    ("helm releases", "helm list -A"),
    ("metrics-server args", 'kubectl -n kube-system get deploy metrics-server -o jsonpath="{.spec.template.spec.containers[*].args}"'),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rg", default="cloud-project-rg")
    ap.add_argument("--app", default="clip-service-aca")
    ap.add_argument("--region", default="centralindia")
    ap.add_argument("--since", default=(dt.date.today() - dt.timedelta(days=60)).isoformat())
    ap.add_argument("--kubectl", action="store_true")
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    out(f"# azure snapshot {dt.datetime.now().isoformat(timespec='seconds')} | rg={a.rg} app={a.app} region={a.region}")
    section("az CLI version", "az version -o json")
    acct = sh_json("az account show -o json") or {}
    out(f"\n===== subscription =====\nname={acct.get('name')} state={acct.get('state')}")
    if acct.get("id"):
        section("subscription policies (offer type, spending limit)",
                f'az rest --method get --url "https://management.azure.com/subscriptions/{acct["id"]}'
                f'?api-version=2020-01-01" --query subscriptionPolicies -o json')
    section("resource groups", 'az group list --query "[].{name:name, location:location}" -o table')
    section("ALL resources in the subscription (anything listed may be billing)",
            'az resource list --query "[].{name:name, type:type, rg:resourceGroup, location:location, sku:sku.name}" -o table', 300)
    clusters = aks_section(a.rg)
    aca_section(a.rg, a.app)
    section("budgets", "az consumption budget list -o json", 120)
    spend_section(a.since, dt.date.today().isoformat())
    price_section(clusters, a.region)
    if a.kubectl:
        out("\n##### in-cluster configuration #####")
        for title, cmd in K8S:
            section(title, cmd, 120)
        txt, _ = sh("kubectl get pods -A -o wide")
        lines = txt.splitlines()
        out("\n===== pods related to KEDA =====\n" + "\n".join(lines[:1] + [l for l in lines[1:] if "keda" in l.lower()]))
    path = os.path.join(OUT, "bundle_5_azure.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(LINES) + "\n")
    print(f"wrote {path} ({os.path.getsize(path) // 1024} KB)")
    if a.kubectl:
        print("If you started the cluster only for this, stop it now:  az aks stop -n <cluster> -g", a.rg)


if __name__ == "__main__":
    main()