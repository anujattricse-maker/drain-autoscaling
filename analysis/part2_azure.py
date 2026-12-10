#!/usr/bin/env python3
r"""
analysis/part2_azure.py: paired Azure validation of DRAIN against HPA on AKS (files in results2/).
Outputs
  results2/part2_runs.csv
  paper/generated/tab_azure.tex          per policy and load, median [min--max] over seeds
  paper/generated/tab_azure_paired.tex   per seed, DRAIN minus HPA on the burst workload
  paper/generated/numbers_azure.tex      LaTeX macros used in the paper text (\AzGpDrain and others)
  paper/figures/fig_azure_timeline.pdf   replicas and request latencies for the first common seed
"""
import glob
import os
import re

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES = os.path.join(ROOT, "results2")
GEN = os.path.join(ROOT, "paper", "generated")
FIG = os.path.join(ROOT, "paper", "figures")
T1, T2, DUR, TO, SLO = 180.0, 180.0, 600.0, 30.0, 2.0
NODE_H = 0.0896 + 10.207 / 730           # Standard_B2s_v2 + 64 GB Premium SSD (P6) OS disk, per hour
POD_S = 0.125 * NODE_H / 3600
DISP_RS = 0.2 * DUR                      # dispatcher request (50m) = 0.2 replica-equivalents for 600 s
TAG = re.compile(r"^(HPA|DRAIN)_(burst|steady)_s(\d+)$")
COL = {"HPA": "tab:blue", "DRAIN": "tab:red"}


def load(tag):
    req = pd.read_csv(os.path.join(RES, f"{tag}_req.csv"))
    req["status"] = pd.to_numeric(req["status"], errors="coerce").fillna(0).astype(int)
    xd = req["x_drain"] if "x_drain" in req.columns else pd.Series([""] * len(req))
    req["x"] = xd.fillna("").astype(str)
    req["ok"] = req["status"].eq(200)
    req["fast"] = req["status"].eq(503) & req["x"].isin(["rejected", "expired"])
    req["lat"] = pd.to_numeric(req["latency_ms"], errors="coerce") / 1000.0
    req["t"] = pd.to_numeric(req["t_rel"], errors="coerce")
    t0 = float((req["send_epoch"] - req["t"]).median())
    rep = pd.read_csv(os.path.join(RES, f"{tag}_replicas.csv")).apply(pd.to_numeric, errors="coerce")
    rep = rep.dropna(subset=["epoch"]).sort_values("epoch").reset_index(drop=True)
    rep["replicas"] = rep["replicas"].replace(0, np.nan).ffill().bfill()   # failed kubectl polls were logged as 0
    rep["t"] = rep["epoch"] - t0
    return req, rep


def rep_seconds(rep, a=0.0, b=DUR):
    t, n, tot = rep["t"].to_numpy(), rep["replicas"].to_numpy(), 0.0
    for i in range(len(t) - 1):
        lo, hi = max(a, t[i]), min(b, t[i + 1])
        if hi > lo:
            tot += n[i] * (hi - lo)
    return tot


def metrics(tag):
    pol, pat, seed = TAG.match(tag).groups()
    req, rep = load(tag)
    lat30 = req["lat"].where(req["ok"], TO)
    st = req[(req["t"] >= T1) & (req["t"] < T1 + T2)] if pat == "burst" else req
    rs = rep_seconds(rep) + (DISP_RS if pol == "DRAIN" else 0.0)
    m = dict(policy=pol, pattern=pat, seed=int(seed), n=len(req), fail=100 * (~req["ok"]).mean(),
             fast=100 * req["fast"].mean(), gp2=100 * (st["ok"] & (st["lat"] <= SLO)).mean(),
             p95ok=st.loc[st["ok"], "lat"].quantile(0.95), rs=rs,
             cost=100 * 1000 * rs * POD_S / max(1, int(req["ok"].sum())),
             max_rep=rep["replicas"].max(), react=np.nan, to_max=np.nan, recover=np.nan)
    if pat == "burst":
        post = rep[(rep["t"] >= T1) & (rep["t"] <= DUR)]
        pre = rep.loc[rep["t"] < T1, "replicas"]
        base = pre.iloc[-1] if len(pre) else 1
        up = post[post["replicas"] > base]
        if len(up):
            m["react"] = up["t"].iloc[0] - T1
            mx = post["replicas"].max()
            m["to_max"] = post.loc[post["replicas"] >= mx, "t"].iloc[0] - T1
        edges = np.arange(T1, T1 + T2 + 60, 5.0)
        p90 = [lat30[(req["t"] >= a) & (req["t"] < a + 5)].quantile(0.9) for a in edges]
        thr = max(SLO, 3 * req.loc[(req["t"] < T1) & req["ok"], "lat"].median())
        m["recover"] = next((edges[k] - T1 for k in range(len(edges) - 2)
                             if all(x <= thr for x in p90[k:k + 3])), np.nan)
    return m


def fmt(s, d=1):
    s = pd.Series(s, dtype=float).dropna()
    if s.empty:
        return "--"
    return f"{s.median():.{d}f} [{s.min():.{d}f}--{s.max():.{d}f}]"


def num(x, d=0):
    return "--" if pd.isna(x) else f"{x:.{d}f}"


def write_tex(df, name, caption, label, colfmt, wide=False):
    env = "table*" if wide else "table"
    width = "\\textwidth" if wide else "\\columnwidth"
    body = "\n".join(" & ".join(str(x) for x in row) + r" \\" for row in df.itertuples(index=False))
    tex = [f"\\begin{{{env}}}[t]", "\\centering", f"\\caption{{{caption}}}", f"\\label{{{label}}}",
           "\\scriptsize", "\\setlength{\\tabcolsep}{3pt}", f"\\begin{{adjustbox}}{{max width={width}}}",
           f"\\begin{{tabular}}{{{colfmt}}}", "\\toprule", " & ".join(df.columns) + r" \\", "\\midrule", body,
           "\\bottomrule", "\\end{tabular}", "\\end{adjustbox}", f"\\end{{{env}}}"]
    with open(os.path.join(GEN, name), "w", encoding="utf-8") as f:
        f.write("\n".join(tex) + "\n")


def fig_timeline(seed):
    fig, axes = plt.subplots(2, 1, figsize=(7, 5.2), sharex=True)
    for pol in ("HPA", "DRAIN"):
        tag = f"{pol}_burst_s{seed}"
        if not os.path.exists(os.path.join(RES, f"{tag}_req.csv")):
            continue
        req, rep = load(tag)
        r = rep[(rep["t"] >= 150) & (rep["t"] <= 480)]
        axes[0].step(r["t"], r["replicas"], where="post", color=COL[pol], label=pol)
        w = req[(req["t"] >= 150) & (req["t"] <= 480)]
        good, bad = w[w["ok"]], w[~w["ok"]]
        axes[1].scatter(good["t"], good["lat"], s=3, color=COL[pol], alpha=0.4, label=f"{pol} succeeded")
        axes[1].scatter(bad["t"], bad["lat"].clip(lower=0.05), s=12, marker="x", color=COL[pol],
                        label=f"{pol} failed")
    for ax in axes:
        ax.axvspan(T1, T1 + T2, color="grey", alpha=0.1)
    axes[0].set_ylabel("replicas")
    axes[0].legend(fontsize=8)
    axes[1].set_yscale("log")
    axes[1].set_ylabel("latency (s)")
    axes[1].legend(fontsize=7, ncol=2)
    axes[1].set_xlabel(f"send time (s since start of run), burst workload, seed {seed}")
    fig.tight_layout()
    fig.savefig(os.path.join(FIG, "fig_azure_timeline.pdf"))
    plt.close(fig)


def main():
    for d in (GEN, FIG):
        os.makedirs(d, exist_ok=True)
    tags = sorted(os.path.basename(f)[:-8] for f in glob.glob(os.path.join(RES, "*_req.csv")))
    tags = [t for t in tags if TAG.match(t)]
    if not tags:
        print("No Part II runs found in results2/. Run the Azure session (Phase 7) first.")
        return
    df = pd.DataFrame([metrics(t) for t in tags])
    df.to_csv(os.path.join(RES, "part2_runs.csv"), index=False)
    pd.set_option("display.width", 220)
    print(df.round(2).to_string(index=False))

    rows = []
    for (pat, pol), g in df.groupby(["pattern", "policy"]):
        rows.append({"Load": pat, "Policy": pol, "Seeds": len(g), "Goodput $\\le$2 s (\\%)": fmt(g["gp2"]),
                     "Fail (\\%)": fmt(g["fail"]), "Fast-fail (\\%)": fmt(g["fast"]),
                     "p95 ok (s)": fmt(g["p95ok"]), "Replica-s": fmt(g["rs"], 0),
                     "React (s)": fmt(g["react"], 0), "Recover (s)": fmt(g["recover"], 0),
                     "Cents/1k ok": fmt(g["cost"], 2)})
    write_tex(pd.DataFrame(rows), "tab_azure.tex",
              "Azure validation on AKS, median [min--max] over seeds. Goodput and p95 refer to the burst phase "
              "for burst runs. Fast-fail counts requests that DRAIN rejected at arrival or expired before "
              "service. Replica-seconds include the DRAIN dispatcher as 0.2 replica-equivalents. Recovery counts "
              "every failure, including fast failures, at 30~s. Cost is pod-attributable, in US cents per 1,000 "
              "successful requests at Central India list prices.",
              "tab:azure", "llccccccccc", wide=True)

    lines = ["% generated by analysis/part2_azure.py"]

    def nc(k, v):
        lines.append(f"\\newcommand{{\\{k}}}{{{v}}}")

    for pat, suffix in (("burst", ""), ("steady", "Steady")):
        g0 = df[df["pattern"] == pat]
        for pol, k in (("HPA", "Hpa"), ("DRAIN", "Drain")):
            g = g0[g0["policy"] == pol]
            if g.empty:
                continue
            nc(f"AzGp{k}{suffix}", num(g["gp2"].median(), 1))
            nc(f"AzFail{k}{suffix}", num(g["fail"].median(), 1))
            nc(f"AzFast{k}{suffix}", num(g["fast"].median(), 1))
            nc(f"AzRs{k}{suffix}", num(g["rs"].median(), 0))
            if pat == "burst":
                nc(f"AzRec{k}", num(g["recover"].median(), 0))
                nc(f"AzReact{k}", num(g["react"].median(), 0))
                nc(f"AzToMax{k}", num(g["to_max"].median(), 0))

    b = df[df["pattern"] == "burst"]
    seeds = sorted(set(b.loc[b["policy"] == "HPA", "seed"]) & set(b.loc[b["policy"] == "DRAIN", "seed"]))
    nc("AzSeeds", len(seeds))
    if seeds:
        w = b.groupby(["seed", "policy"])[["gp2", "fail", "rs", "recover"]].mean().unstack("policy").loc[seeds]
        dg = w["gp2"]["DRAIN"] - w["gp2"]["HPA"]
        dfl = w["fail"]["DRAIN"] - w["fail"]["HPA"]
        drs = w["rs"]["DRAIN"] - w["rs"]["HPA"]
        drc = w["recover"]["DRAIN"] - w["recover"]["HPA"]
        rows = [{"Seed": s, "$\\Delta$ goodput (pp)": num(dg[s], 1), "$\\Delta$ fail (pp)": num(dfl[s], 1),
                 "$\\Delta$ replica-s": num(drs[s], 0), "$\\Delta$ recover (s)": num(drc[s], 0)} for s in seeds]
        rows.append({"Seed": "Median", "$\\Delta$ goodput (pp)": num(dg.median(), 1),
                     "$\\Delta$ fail (pp)": num(dfl.median(), 1), "$\\Delta$ replica-s": num(drs.median(), 0),
                     "$\\Delta$ recover (s)": num(drc.median(), 0)})
        write_tex(pd.DataFrame(rows), "tab_azure_paired.tex",
                  "Paired differences on Azure, DRAIN minus HPA, for burst runs that share a seed. Positive "
                  "goodput differences favour DRAIN, negative replica-second differences favour DRAIN.",
                  "tab:azpaired", "lcccc")
        nc("AzDiffGp", f"{num(dg.median(), 1)} [{num(dg.min(), 1)}, {num(dg.max(), 1)}]")
        nc("AzDiffRs", f"{num(drs.median(), 0)} [{num(drs.min(), 0)}, {num(drs.max(), 0)}]")
        nc("AzBetterSeeds", f"{int((dg > 0).sum())} of {len(seeds)}")
        fig_timeline(seeds[0])

    with open(os.path.join(GEN, "numbers_azure.tex"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"wrote tab_azure.tex, numbers_azure.tex ({len(lines) - 1} macros) and the Azure figure")


if __name__ == "__main__":
    main()