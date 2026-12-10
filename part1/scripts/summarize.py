import glob
import os

import pandas as pd

rows = []
for f in sorted(glob.glob("results/*_req.csv")):
    tag = os.path.basename(f).replace("_req.csv", "")
    d = pd.read_csv(f)
    d["ok"] = d["status"] == 200
    d["lat"] = d["latency_ms"].where(d["ok"], 30000)
    rows.append(dict(
        run=tag,
        n=len(d),
        fail_pct=round(100 * (~d["ok"]).mean(), 1),
        sla2s_pct=round(100 * (d["lat"] > 2000).mean(), 1),
        sla800_pct=round(100 * (d["lat"] > 800).mean(), 1),
        p50=int(d["lat"].quantile(0.5)),
        p95=int(d["lat"].quantile(0.95)),
        p99=int(d["lat"].quantile(0.99)),
    ))
print(pd.DataFrame(rows).to_string(index=False))
print("failed requests are counted at 30000 ms (the client timeout)")
