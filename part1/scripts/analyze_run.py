import sys
import pandas as pd

tag = sys.argv[1]
req = pd.read_csv(f"results/{tag}_req.csv")
rep = pd.read_csv(f"results/{tag}_replicas.csv").fillna(0)
t0 = (req["send_epoch"] - req["t_rel"]).median()
rep["t"] = rep["epoch"] - t0
req["b"] = (req["t_rel"] // 10 * 10).astype(int)
req["ok"] = req["status"] == 200

rows = []
for b, g in req.groupby("b"):
    okl = g.loc[g["ok"], "latency_ms"]
    r = rep[(rep["t"] >= b) & (rep["t"] < b + 10)]
    rows.append(dict(
        t=b,
        sent=len(g),
        fail=int((~g["ok"]).sum()),
        p50=okl.quantile(0.5) if len(okl) else float("nan"),
        p95=okl.quantile(0.95) if len(okl) else float("nan"),
        replicas=int(r["replicas"].max()) if len(r) else -1,
        ready=int(r["ready"].max()) if len(r) else -1,
    ))
print(pd.DataFrame(rows).round(0).to_string(index=False))
print()
print(req[~req["ok"]].groupby(["status", "error"], dropna=False).size())