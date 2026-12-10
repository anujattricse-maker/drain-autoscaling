import datetime as dt
import sys
import pandas as pd

for name in sys.argv[1:]:
    df = pd.read_csv(f"{name}_stats_history.csv")
    df = df[df["Name"] == "Aggregated"].copy()
    df["f"] = pd.to_numeric(df["Total Failure Count"], errors="coerce").fillna(0)
    df["new"] = df["f"].diff().fillna(df["f"])
    df["bucket"] = (df["Timestamp"] // 10) * 10
    g = df.groupby("bucket")["new"].sum()
    g = g[g > 0]
    print(name, "total failures:", int(df["f"].iloc[-1]))
    for b, n in g.items():
        print("  ", dt.datetime.fromtimestamp(b).strftime("%H:%M:%S"), int(n))