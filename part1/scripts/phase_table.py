import glob
import os
import re

import pandas as pd

rows = []
for f in sorted(glob.glob("results/*_burst_r*_req.csv")):
    tag = os.path.basename(f)[:-8]
    m = re.match(r"^([ABC])_burst_r(\d+)$", tag)
    if not m:
        continue
    d = pd.read_csv(f)
    d["ok"] = d["status"] == 200
    for ph, g in d.groupby("phase"):
        okl = g.loc[g["ok"], "latency_ms"]
        rows.append(dict(variant=m.group(1), rep=int(m.group(2)), phase=ph,
                         n=len(g), fail_pct=100 * (~g["ok"]).mean(),
                         p50=okl.quantile(0.5), p95=okl.quantile(0.95)))
df = pd.DataFrame(rows)


def fmt(s, d=0):
    s = s.dropna()
    return f"{s.median():.{d}f} [{s.min():.{d}f}-{s.max():.{d}f}]"


out = []
for (v, ph), g in df.groupby(["variant", "phase"]):
    out.append(dict(variant=v, phase=ph, fail_pct=fmt(g.fail_pct, 1),
                    p50_ok_ms=fmt(g.p50), p95_ok_ms=fmt(g.p95)))
res = pd.DataFrame(out)
res["o"] = res["phase"].map({"base1": 0, "burst": 1, "base2": 2})
res = res.sort_values(["variant", "o"]).drop(columns="o")
print(res.to_string(index=False))
res.to_csv("results_phase_table.csv", index=False)
print("latency percentiles use successful requests only; median [min-max] over 3 runs")
