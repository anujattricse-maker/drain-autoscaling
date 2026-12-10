import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

runs = {
    "HPA (A)": "variant_a_run2",
    "KEDA (B)": "variant_b_run1",
    "Container Apps (C)": "variant_c_run1",
}

# Graph 1: rolling P95 latency over time
fig, ax = plt.subplots(figsize=(10, 5))
for label, prefix in runs.items():
    df = pd.read_csv(f"{prefix}_stats_history.csv")
    df = df[df["Name"] == "Aggregated"].copy()
    df["t"] = df["Timestamp"] - df["Timestamp"].iloc[0]
    df["p95"] = pd.to_numeric(df["95%"], errors="coerce")
    ax.plot(df["t"], df["p95"], label=label)
ax.axhline(800, color="red", linestyle="--", label="800 ms SLA")
ax.set_xlabel("Time (s)")
ax.set_ylabel("P95 latency (ms)")
ax.set_title("P95 latency over time under burst traffic")
ax.legend()
fig.savefig("p95_over_time.png", dpi=200, bbox_inches="tight")

# Graph 2 and summary table: final percentiles
rows = []
for label, prefix in runs.items():
    s = pd.read_csv(f"{prefix}_stats.csv")
    s = s[s["Name"] == "Aggregated"].iloc[0]
    rows.append({
        "Variant": label,
        "Requests": int(s["Request Count"]),
        "Failures": int(s["Failure Count"]),
        "P50": s["50%"], "P90": s["90%"], "P95": s["95%"],
        "P99": s["99%"], "Max": s["Max Response Time"],
    })
table = pd.DataFrame(rows)
print(table.to_string(index=False))
table.to_csv("summary_table.csv", index=False)

fig, ax = plt.subplots(figsize=(8, 5))
table.set_index("Variant")[["P50", "P95", "P99"]].plot(kind="bar", ax=ax)
ax.axhline(800, color="red", linestyle="--")
ax.set_ylabel("Latency (ms)")
ax.set_title("Latency percentiles by autoscaler")
plt.xticks(rotation=0)
fig.savefig("percentiles_bar.png", dpi=200, bbox_inches="tight")