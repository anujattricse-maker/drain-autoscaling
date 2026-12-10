import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

runs = {
    "HPA (A)": "variant_a_run2",
    "KEDA (B)": "variant_b_run1",
    "Container Apps (C)": "variant_c_run1",
}
# Burst and baseline windows (seconds), taken from the BurstShape stages
BURSTS = [(60, 150), (270, 420)]
BASELINES = [(0, 60), (150, 270), (420, 600)]


def load(prefix):
    df = pd.read_csv(f"{prefix}_stats_history.csv")
    df = df[df["Name"] == "Aggregated"].copy()
    df["t"] = df["Timestamp"] - df["Timestamp"].iloc[0]
    df["n"] = pd.to_numeric(df["Total Request Count"], errors="coerce").fillna(0)
    avg = pd.to_numeric(df["Total Average Response Time"], errors="coerce").fillna(0)
    df["total"] = df["n"] * avg
    return df.reset_index(drop=True)


def at(df, t):
    rows = df[df["t"] <= t]
    if rows.empty:
        return 0.0, 0.0
    r = rows.iloc[-1]
    return r["n"], r["total"]


def span_stats(df, spans):
    total, count = 0.0, 0.0
    for a, b in spans:
        n0, T0 = at(df, a)
        n1, T1 = at(df, b)
        total += T1 - T0
        count += n1 - n0
    return (total / count if count else float("nan")), count


fig, ax = plt.subplots(figsize=(10, 5))
for label, prefix in runs.items():
    df = load(prefix)
    wn = df["n"].diff(5)
    wt = df["total"].diff(5)
    df["win_mean"] = (wt / wn).where(wn > 0)
    ax.plot(df["t"], df["win_mean"], label=label)
for a, b in BURSTS:
    ax.axvspan(a, b, color="grey", alpha=0.15)
ax.set_xlabel("Time (s)")
ax.set_ylabel("Mean latency per 5 s window (ms)")
ax.set_title("Mean latency over time (grey = burst periods)")
ax.legend()
fig.savefig("latency_windowed.png", dpi=200, bbox_inches="tight")

rows = []
for label, prefix in runs.items():
    df = load(prefix)
    base, nb = span_stats(df, BASELINES)
    burst, nu = span_stats(df, BURSTS)
    rows.append({
        "Variant": label,
        "Baseline mean (ms)": round(base),
        "Baseline requests": int(nb),
        "Burst mean (ms)": round(burst),
        "Burst requests": int(nu),
    })
table = pd.DataFrame(rows)
print(table.to_string(index=False))
table.to_csv("phase_table.csv", index=False)