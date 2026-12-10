#!/usr/bin/env python3
"""
analysis/figure_data.py: write the plotted data of the paper's time-series figures from the raw logs.

Reads only raw files in this repository and writes small CSVs that the TikZ/pgfplots figures of the paper read:
  p1req_{A,B,C}_{ok,fail,rep}.csv   Figure 1 top: every request around the burst (runs A r1, B r1, C r2)
  p1rep_{A,B,C}.csv                 Figure 1 bottom left: replica count of the first burst run of each variant
  azure_{HPA,DRAIN}_{ok,fail,rep}.csv  Figure 4: Azure validation, burst seed 11
  simtl_{rep,q}_{HPA,KPA,DRAIN}.csv    Figure 3 bottom: one simulated burst run (seed 1)
Columns: t,lat (s, failures drawn at 30 s) for requests and t,n (or t,y) for step series.

Usage:  python analysis/figure_data.py [output folder]      (default: paper/data)
"""
import os
import sys

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "analysis"))
sys.path.insert(0, os.path.join(ROOT, "sim"))
import part1_figures as p1          # noqa: E402  (same loading rules as the Part I tables)
import part2_azure as p2            # noqa: E402  (same loading rules as the Azure tables)

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "paper", "data")
TO = 30.0


def steps(rep, a, b):
    """Replica count as a step series clipped to [a, b], keeping only the points where the count changes."""
    r = rep[["t", "replicas"]].dropna()
    before = r[r["t"] < a].tail(1).assign(t=a)
    r = pd.concat([before, r[(r["t"] >= a) & (r["t"] <= b)]])
    keep = r["replicas"].ne(r["replicas"].shift())
    r = pd.concat([r[keep], r.tail(1).assign(t=b)]).reset_index(drop=True)
    pts = []                                       # explicit corners, so a plain line plot draws steps
    for i, (t, n) in enumerate(zip(r["t"], r["replicas"])):
        if i:
            pts.append((t, pts[-1][1]))
        pts.append((t, n))
    out = pd.DataFrame(pts, columns=["t", "n"])
    return out[out["t"].ne(out["t"].shift()) | out["n"].ne(out["n"].shift())]


def write(df, name, cols):
    df[cols].round(3).to_csv(os.path.join(OUT, name), index=False)


def requests(req, a, b):
    w = req[(req["t"] >= a) & (req["t"] <= b)]
    ok = w[w["ok"]][["t", "lat"]]
    bad = w[~w["ok"]][["t"]].assign(lat=TO)
    return ok, bad


def main():
    os.makedirs(OUT, exist_ok=True)
    # Figure 1, top row and bottom left
    for v, tag in (("A", "A_burst_r1"), ("B", "B_burst_r1"), ("C", "C_burst_r2")):
        req, rep = p1.load(tag)
        ok, bad = requests(req, 170, 400)
        write(ok, f"p1req_{v}_ok.csv", ["t", "lat"])
        write(bad, f"p1req_{v}_fail.csv", ["t", "lat"])
        write(steps(rep, 170, 400), f"p1req_{v}_rep.csv", ["t", "n"])
        print(f"Part I {tag}: {len(ok)} succeeded and {len(bad)} failed requests in 170-400 s")
    for v in "ABC":
        _, rep = p1.load(f"{v}_burst_r1")
        write(steps(rep, 0, 600), f"p1rep_{v}.csv", ["t", "n"])
    # Figure 4, Azure validation seed 11
    for pol in ("HPA", "DRAIN"):
        req, rep = p2.load(f"{pol}_burst_s11")
        ok, bad = requests(req, 150, 450)
        write(ok, f"azure_{pol}_ok.csv", ["t", "lat"])
        write(bad, f"azure_{pol}_fail.csv", ["t", "lat"])
        write(steps(rep, 150, 450), f"azure_{pol}_rep.csv", ["t", "n"])
        print(f"Azure {pol} seed 11: {len(ok)} succeeded and {len(bad)} failed requests in 150-450 s")
    # Figure 3 bottom, simulated burst run with seed 1 (trace columns: time, replicas, ready, in system)
    try:
        import simulator as sim
    except ImportError as e:                       # the simulator needs only numpy and pandas
        print("simulator not importable, skipping simtl_*:", e)
        return
    for pol, key in (("HPA", "HPA"), ("KPA-like", "KPA"), ("DRAIN", "DRAIN")):
        tr = pd.DataFrame(sim.run_one(pol, "burst", 1)[1].trace).iloc[:, :4]
        tr.columns = ["t", "rep", "ready", "q"]
        tr = tr[(tr["t"] >= 0) & (tr["t"] <= 600)]
        write(tr.rename(columns={"rep": "y"}), f"simtl_rep_{key}.csv", ["t", "y"])
        write(tr.rename(columns={"q": "y"}), f"simtl_q_{key}.csv", ["t", "y"])
    print("wrote figure data to", OUT)


if __name__ == "__main__":
    main()
