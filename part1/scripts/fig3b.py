import os

import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

df = pd.read_csv("results_per_run.csv")
cols = {"A": "tab:blue", "B": "tab:orange", "C": "tab:green"}
marks = {"burst": "o", "steady": "s"}
off = {"A": (6, -12), "B": (6, 6), "C": (6, 6)}
panels = [("cost1k_attr", "pod-attributable cost per 1,000 requests (USD)"),
          ("cost1k_sys", "whole-cluster cost per 1,000 requests (USD)")]
fig, axes = plt.subplots(1, 2, figsize=(11, 4.5), sharex=True)
for ax, (col, lab) in zip(axes, panels):
    for (v, p), g in df.groupby(["variant", "pattern"]):
        x = g["sla2s"]
        y = g[col]
        ax.scatter(x, y, marker=marks[p], color=cols[v], alpha=0.35, s=25)
        ax.scatter(x.median(), y.median(), marker=marks[p], color=cols[v], s=80, edgecolor="black")
        ax.annotate(f"{v} {p}", (x.median(), y.median()), textcoords="offset points", xytext=off[v], fontsize=8)
    ax.set_xlabel("requests over 2 s incl. failures (%)")
    ax.set_ylabel(lab)
fig.tight_layout()
os.makedirs("figures", exist_ok=True)
fig.savefig("figures/fig3_cost_sla_v2.png", dpi=200)
print("saved figures/fig3_cost_sla_v2.png")
