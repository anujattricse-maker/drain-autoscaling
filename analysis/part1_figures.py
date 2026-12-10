#!/usr/bin/env python3
"""
analysis/part1_figures.py: Part I (measurement) tables and figures from the 18 Azure runs in part1/results.
Outputs
  paper/generated/tab_part1_main.tex    per variant and load, median [min--max] over three runs
  paper/generated/tab_part1_mech.tex    per burst run, scaling dynamics and cost of the burst
  paper/generated/part1_runs.csv        all per-run metrics
  paper/figures/fig_part1_requests.pdf  latency of every request around the burst, with replica counts
  paper/figures/fig_part1_replicas.pdf  replica counts of the first burst run of each variant
  paper/figures/fig_part1_cost.pdf      goodput against cost per 1,000 successful requests
Prices are Central India pay-as-you-go list prices (Azure Retail Prices API, 13 Oct 2026).
"""
import os
import re

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES = os.path.join(ROOT, "part1", "results")
GEN = os.path.join(ROOT, "paper", "generated")
FIG = os.path.join(ROOT, "paper", "figures")
T1, T2, DUR, TO, SLO = 180.0, 180.0, 600.0, 30.0, 2.0
NODE_H = 0.0896 + 19.71 / 730            # Standard_B2s_v2 + 128 GB Premium SSD (P10) OS disk, per hour
POD_S = 0.125 * NODE_H / 3600            # 250m CPU request = 1/8 of a 2-vCPU node, per second
SYS_H = 3 * NODE_H + 3 * 0.005           # 3 nodes + 3 Standard public IPs (load balancer rules excluded)
ACA_S = 0.5 * 0.000024 + 1.0 * 0.000003  # Container Apps 0.5 vCPU + 1 GiB, active rate, per second
ACA_REQ = 0.40 / 1e6
SVC = 0.196                              # mean service time per request (s), measured in Part I
LABEL = {"A": "A: AKS + HPA", "B": "B: AKS + KEDA", "C": "C: Container Apps"}
COL = {"A": "tab:blue", "B": "tab:orange", "C": "tab:green"}
TAGS = [f"{v}_{p}_r{r}" for v in "ABC" for p in ("burst", "steady") for r in (1, 2, 3)]


def load(tag):
    req = pd.read_csv(os.path.join(RES, f"{tag}_req.csv"))
    req["status"] = pd.to_numeric(req["status"], errors="coerce").fillna(0).astype(int)
    req["ok"] = req["status"].eq(200)
    req["lat"] = pd.to_numeric(req["latency_ms"], errors="coerce") / 1000.0
    req["t"] = pd.to_numeric(req["t_rel"], errors="coerce")
    req["rto"] = req["error"].astype(str).str.contains("ReadTimeout")
    t0 = float((req["send_epoch"] - req["t"]).median())
    rep = pd.read_csv(os.path.join(RES, f"{tag}_replicas.csv")).apply(pd.to_numeric, errors="coerce")
    rep = rep.dropna(subset=["epoch"]).sort_values("epoch").reset_index(drop=True)
    rep["replicas"] = rep["replicas"].replace(0, np.nan).ffill().bfill()   # az CLI glitches were logged as 0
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
    v, p, r = re.match(r"^([ABC])_(burst|steady)_r(\d+)$", tag).groups()
    req, rep = load(tag)
    ok = req["ok"]
    lat30 = req["lat"].where(ok, TO)
    st = req[(req["t"] >= T1) & (req["t"] < T1 + T2)] if p == "burst" else req
    rs, n_ok = rep_seconds(rep), max(1, int(ok.sum()))
    m = dict(tag=tag, variant=v, pattern=p, rep=int(r), n=len(req), fail=100 * (~ok).mean(),
             gp2=100 * (st["ok"] & (st["lat"] <= SLO)).mean(), p50=1000 * lat30.median(),
             p95ok=st.loc[st["ok"], "lat"].quantile(0.95),
             max_rep=rep.loc[(rep["t"] >= 0) & (rep["t"] <= DUR), "replicas"].max(),
             rs=rs, rto=int(req["rto"].sum()), react=np.nan, to_max=np.nan, recover=np.nan,
             post=np.nan, wasted=np.nan)
    if v == "C":                      # US cents per 1,000 successful requests
        m["c_pod"] = m["c_sys"] = 100 * 1000 * (rs * ACA_S + len(req) * ACA_REQ) / n_ok
    else:
        m["c_pod"] = 100 * 1000 * rs * POD_S / n_ok
        m["c_sys"] = 100 * 1000 * SYS_H * DUR / 3600 / n_ok
    if p == "burst":
        post = rep[(rep["t"] >= T1) & (rep["t"] <= DUR)]
        pre = rep.loc[rep["t"] < T1, "replicas"]
        base = pre.iloc[-1] if len(pre) else 1
        up = post[post["replicas"] > base]
        mx = post["replicas"].max()
        m["react"] = up["t"].iloc[0] - T1 if len(up) else np.nan
        m["to_max"] = post.loc[post["replicas"] >= mx, "t"].iloc[0] - T1
        edges = np.arange(T1, T1 + T2 + 60, 5.0)
        p90 = [lat30[(req["t"] >= a) & (req["t"] < a + 5)].quantile(0.9) for a in edges]
        thr = max(SLO, 3 * req.loc[(req["t"] < T1) & ok, "lat"].median())
        m["recover"] = next((edges[k] - T1 for k in range(len(edges) - 2)
                             if all(x <= thr for x in p90[k:k + 3])), np.nan)
        m["post"] = 100 * (rep_seconds(rep, T1 + T2, DUR) - (DUR - T1 - T2)) / rs
        if v == "A":                  # FIFO replicas: every timed-out request was still computed
            m["wasted"] = m["rto"] * SVC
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


def tables(df):
    rows = []
    for v in "ABC":
        for p in ("burst", "steady"):
            g = df[(df["variant"] == v) & (df["pattern"] == p)]
            rows.append({"Variant": LABEL[v], "Load": p, "Fail (\\%)": fmt(g["fail"]),
                         "Goodput (\\%)": fmt(g["gp2"]), "p50 (ms)": fmt(g["p50"], 0),
                         "p95 ok (s)": fmt(g["p95ok"], 1), "Max rep.": fmt(g["max_rep"], 0),
                         "Replica-s": fmt(g["rs"], 0), "React (s)": fmt(g["react"], 0),
                         "To max (s)": fmt(g["to_max"], 0), "Pod cost": fmt(g["c_pod"], 2),
                         "System cost": fmt(g["c_sys"], 2)})
    write_tex(pd.DataFrame(rows), "tab_part1_main.tex",
              "Part I results, median [min--max] over three runs. Goodput is the share of requests that "
              "succeeded within 2~s, measured over the burst phase for burst runs and over the whole run for "
              "steady runs. p50 counts failures at the 30~s client timeout. p95 uses the successful requests of "
              "the same window. Costs are US cents per 1,000 successful requests at Central India list prices, "
              "either for the pods' share of the nodes (pod) or for the whole three-node cluster (system). "
              "For Container Apps both equal the per-second replica charge plus request charges.",
              "tab:p1main", "llcccccccccc", wide=True)
    rows = []
    for _, r in df[df["pattern"] == "burst"].sort_values(["variant", "rep"]).iterrows():
        rows.append({"Run": f"{r['variant']} r{r['rep']}", "React (s)": num(r["react"]),
                     "To max (s)": num(r["to_max"]), "Recover (s)": num(r["recover"]),
                     "Read timeouts": int(r["rto"]), "Wasted (s)": num(r["wasted"]),
                     "Post-burst (\\%)": num(r["post"], 1), "Burst p95 ok (s)": num(r["p95ok"], 1)})
    write_tex(pd.DataFrame(rows), "tab_part1_mech.tex",
              "Burst dynamics per run, in seconds after burst onset. Recovery is the first 5~s send window from "
              "which the 90th-percentile latency (failures at 30~s) stays at or below the larger of 2~s and three "
              "times the pre-burst median for 15~s. Wasted is the estimated replica time spent on requests whose "
              "clients had already timed out (read timeouts times the 0.196~s mean service time), reported for A, "
              "whose replicas serve their own queues in arrival order. Post-burst is the share of replica-seconds "
              "spent after the burst above the single replica that the base load needs.",
              "tab:p1mech", "lccccccc")


def fig_requests():
    fig, axes = plt.subplots(3, 1, figsize=(7, 7.5), sharex=True)
    for ax, tag in zip(axes, ["A_burst_r1", "B_burst_r1", "C_burst_r2"]):
        req, rep = load(tag)
        w = req[(req["t"] >= 170) & (req["t"] <= 400)]
        good, bad = w[w["ok"]], w[~w["ok"]]
        ax.scatter(good["t"], good["lat"], s=3, color=COL[tag[0]], alpha=0.5, label="succeeded")
        ax.scatter(bad["t"], np.full(len(bad), TO), s=10, marker="x", color="red", label="failed (shown at 30 s)")
        ax.axvspan(T1, T1 + T2, color="grey", alpha=0.1)
        ax.set_yscale("log")
        ax.set_ylim(0.1, 45)
        ax.set_ylabel("latency (s)")
        ax.set_title(f"{LABEL[tag[0]]}, run {tag[-1]}", fontsize=9)
        ax2 = ax.twinx()
        r = rep[(rep["t"] >= 170) & (rep["t"] <= 400)]
        ax2.step(r["t"], r["replicas"], where="post", color="black", lw=1)
        ax2.set_ylim(0, 6)
        ax2.set_ylabel("replicas")
    axes[0].legend(loc="upper right", fontsize=7)
    axes[-1].set_xlabel("send time (s since start of run), shaded = burst")
    fig.tight_layout()
    fig.savefig(os.path.join(FIG, "fig_part1_requests.pdf"))
    plt.close(fig)


def fig_replicas():
    fig, ax = plt.subplots(figsize=(7, 3.2))
    for v in "ABC":
        _, rep = load(f"{v}_burst_r1")
        r = rep[(rep["t"] >= 0) & (rep["t"] <= DUR)]
        ax.step(r["t"], r["replicas"], where="post", color=COL[v], label=LABEL[v])
    ax.axvspan(T1, T1 + T2, color="grey", alpha=0.12)
    ax.set_xlabel("time since start of run (s), shaded = 10 req/s burst")
    ax.set_ylabel("replicas")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(FIG, "fig_part1_replicas.pdf"))
    plt.close(fig)


def fig_cost(df):
    fig, ax = plt.subplots(figsize=(6, 4))
    marks = {"burst": "o", "steady": "s"}
    for (v, p), g in df.groupby(["variant", "pattern"]):
        ax.scatter(g["c_pod"], g["gp2"], color=COL[v], marker=marks[p], alpha=0.35, s=20)
        ax.scatter(g["c_pod"].median(), g["gp2"].median(), color=COL[v], marker=marks[p], s=80,
                   edgecolor="black", label=f"{v} {p}")
    ax.set_xscale("log")
    ax.set_xlabel("pod-attributable cost (US cents per 1,000 successful requests)")
    ax.set_ylabel("goodput within 2 s (%)")
    ax.legend(fontsize=7, ncol=2)
    fig.tight_layout()
    fig.savefig(os.path.join(FIG, "fig_part1_cost.pdf"))
    plt.close(fig)


def main():
    for d in (GEN, FIG):
        os.makedirs(d, exist_ok=True)
    missing = [t for t in TAGS if not os.path.exists(os.path.join(RES, f"{t}_req.csv"))]
    if missing:
        print("Missing Part I files in part1/results:", missing)
        return
    df = pd.DataFrame([metrics(t) for t in TAGS])
    df.to_csv(os.path.join(GEN, "part1_runs.csv"), index=False)
    pd.set_option("display.width", 220)
    print(df.drop(columns=["tag"]).round(2).to_string(index=False))
    tables(df)
    fig_requests()
    fig_replicas()
    fig_cost(df)
    print("wrote paper/generated/tab_part1_main.tex, tab_part1_mech.tex and paper/figures/fig_part1_*.pdf")


if __name__ == "__main__":
    main()