import glob
import os
import re

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# ---------------- price inputs (USD): CONFIRM THESE ----------------
NODE_USD_PER_HOUR = 0.0896       # stand-in for Standard_B2s_v2 in Central India: replace with the real price
NODES = 3
NODE_VCPU = 2.0
POD_VCPU_REQUEST = 0.25
ACA_VCPU = 0.5
ACA_GIB = 1.0
ACA_VCPU_USD_S = 0.000024        # active rate, East US list price
ACA_GIB_USD_S = 0.000003
ACA_REQ_USD_PER_MILLION = 0.40   # verify
# ---------------- experiment constants ----------------
TIMEOUT_MS = 30000
SLA_MS = 2000
DURATION = 600
T1 = 180
NAMES = {"A": "A: AKS + HPA", "B": "B: AKS + KEDA", "C": "C: Container Apps"}


def load_run(tag):
    req = pd.read_csv(f"results/{tag}_req.csv")
    rep = pd.read_csv(f"results/{tag}_replicas.csv")
    rep = rep.apply(pd.to_numeric, errors="coerce")
    rep = rep.dropna(subset=["epoch"]).sort_values("epoch").reset_index(drop=True)
    rep["replicas"] = rep["replicas"].replace(0, np.nan).ffill().bfill().fillna(1)
    t0 = (req["send_epoch"] - req["t_rel"]).median()
    rep["t"] = rep["epoch"] - t0
    return req, rep


def replica_seconds(rep):
    r = rep[(rep["t"] >= -15) & (rep["t"] <= DURATION + 15)]
    t = r["t"].clip(0, DURATION).to_numpy()
    n = r["replicas"].to_numpy()
    total = 0.0
    for i in range(len(t) - 1):
        total += n[i] * (t[i + 1] - t[i])
    return total


def reaction(rep):
    pre = rep[rep["t"] < T1]
    base = pre["replicas"].iloc[-1] if len(pre) else 1
    post = rep[(rep["t"] >= T1) & (rep["t"] <= DURATION)]
    up = post[post["replicas"] > base]
    first = up["t"].iloc[0] - T1 if len(up) else np.nan
    mx = post["replicas"].max() if len(post) else np.nan
    atmax = post[post["replicas"] >= mx]
    tmax = atmax["t"].iloc[0] - T1 if len(atmax) else np.nan
    return first, tmax


def costs(variant, rs, n):
    if variant == "C":
        c = rs * (ACA_VCPU * ACA_VCPU_USD_S + ACA_GIB * ACA_GIB_USD_S) + n * ACA_REQ_USD_PER_MILLION / 1e6
        return c, c
    pod = rs * (POD_VCPU_REQUEST / NODE_VCPU) * NODE_USD_PER_HOUR / 3600
    cluster = NODES * NODE_USD_PER_HOUR * DURATION / 3600
    return pod, cluster


rows = []
for f in sorted(glob.glob("results/*_req.csv")):
    tag = os.path.basename(f)[:-8]
    m = re.match(r"^([ABC])_(burst|steady)_r(\d+)$", tag)
    if not m:
        continue
    v, p, rp = m.group(1), m.group(2), int(m.group(3))
    req, rep = load_run(tag)
    ok = req["status"] == 200
    lat = req["latency_ms"].where(ok, TIMEOUT_MS)
    n = len(req)
    rs = replica_seconds(rep)
    c_attr, c_sys = costs(v, rs, n)
    first, tmax = reaction(rep) if p == "burst" else (np.nan, np.nan)
    inwin = rep[(rep["t"] >= 0) & (rep["t"] <= DURATION)]
    rows.append(dict(
        variant=v, pattern=p, rep=rp, n=n,
        fail_pct=100 * (~ok).mean(),
        sla2s=100 * (lat > SLA_MS).mean(),
        sla800=100 * (lat > 800).mean(),
        p50=lat.quantile(0.5), p95=lat.quantile(0.95),
        max_rep=inwin["replicas"].max(), rep_s=rs,
        cost1k_attr=1000 * c_attr / n, cost1k_sys=1000 * c_sys / n,
        react_s=first, to_max_s=tmax,
    ))

df = pd.DataFrame(rows)
df.to_csv("results_per_run.csv", index=False)


def fmt(s, d=1):
    s = s.dropna()
    if len(s) == 0:
        return "n/a"
    return f"{s.median():.{d}f} [{s.min():.{d}f}-{s.max():.{d}f}]"


out = []
for (v, p), g in df.groupby(["variant", "pattern"]):
    out.append(dict(
        variant=v, pattern=p, runs=len(g),
        fail_pct=fmt(g.fail_pct), over2s_pct=fmt(g.sla2s), over800ms_pct=fmt(g.sla800),
        p50_ms=fmt(g.p50, 0), p95_ms=fmt(g.p95, 0),
        max_replicas=fmt(g.max_rep, 0), replica_s=fmt(g.rep_s, 0),
        usd_per_1k_pod=fmt(g.cost1k_attr, 5), usd_per_1k_system=fmt(g.cost1k_sys, 5),
        react_s=fmt(g.react_s, 0), to_max_s=fmt(g.to_max_s, 0),
    ))
tab = pd.DataFrame(out)
tab.to_csv("results_table.csv", index=False)
pd.set_option("display.width", 250)
print(tab.to_string(index=False))
print()
print("failed requests are counted at 30000 ms; median [min-max] over repetitions")
print()
print("Idle cost per hour with zero traffic (USD):")
print("  A pod-attributable:", round(1 * (POD_VCPU_REQUEST / NODE_VCPU) * NODE_USD_PER_HOUR, 5), " whole cluster:", round(NODES * NODE_USD_PER_HOUR, 4))
print("  B pod-attributable: 0.0 (scales to zero)  whole cluster:", round(NODES * NODE_USD_PER_HOUR, 4))
print("  C: about 0.0 (scales to zero)")

os.makedirs("figures", exist_ok=True)

fig, ax = plt.subplots(figsize=(8, 4))
for v in "ABC":
    tag = f"{v}_burst_r1"
    if os.path.exists(f"results/{tag}_replicas.csv"):
        _, rep = load_run(tag)
        r = rep[(rep["t"] >= 0) & (rep["t"] <= DURATION)]
        ax.step(r["t"], r["replicas"], where="post", label=NAMES[v])
ax.axvspan(T1, T1 + 180, alpha=0.12, color="gray")
ax.set_xlabel("time since start of run (s); shaded = 10 req/s burst")
ax.set_ylabel("replicas")
ax.legend()
fig.tight_layout()
fig.savefig("figures/fig2_replicas.png", dpi=200)

fig, ax = plt.subplots(figsize=(6.5, 4.5))
marks = {"burst": "o", "steady": "s"}
cols = {"A": "tab:blue", "B": "tab:orange", "C": "tab:green"}
med = df.groupby(["variant", "pattern"])[["sla2s", "cost1k_attr"]].median().reset_index()
for _, r in med.iterrows():
    ax.scatter(r["sla2s"], r["cost1k_attr"], marker=marks[r["pattern"]], color=cols[r["variant"]], s=70)
    ax.annotate(f"{r['variant']} {r['pattern']}", (r["sla2s"], r["cost1k_attr"]), textcoords="offset points", xytext=(6, 4), fontsize=8)
ax.set_xlabel("requests over 2 s incl. failures (%)")
ax.set_ylabel("pod-attributable cost per 1,000 requests (USD)")
fig.tight_layout()
fig.savefig("figures/fig3_cost_sla.png", dpi=200)
print()
print("saved: results_per_run.csv, results_table.csv, figures/fig2_replicas.png, figures/fig3_cost_sla.png")


