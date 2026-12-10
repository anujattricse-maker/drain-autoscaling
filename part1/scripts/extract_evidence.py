"""
extract_evidence.py
Compact, decision-relevant evidence from the 18 main runs (results/*_req.csv, *_replicas.csv).
Read-only. Run from the project root with the venv active:
    python extract_evidence.py
Writes bundle_out/bundle_4_evidence.txt
"""
import glob
import os
import platform
import re

import numpy as np
import pandas as pd

RES, OUT = "results", "bundle_out"
T1, T2, DUR = 180.0, 180.0, 600.0
TIMEOUT_MS = 30000.0
SLOW_MS = 5000.0
FIXED_LO, FIXED_HI = 15600.0, 15900.0   # fixed ~15.75 s latency mode seen in C_burst_r2
pd.set_option("display.width", 250)
pd.set_option("display.max_columns", 60)
pd.set_option("display.max_rows", 2000)
LINES = []


def out(x=""):
    LINES.append(x if isinstance(x, str) else x.to_string(index=False))


def classify(status, err):
    e = err if isinstance(err, str) else ""
    if status == 200:
        return "ok"
    if status >= 400:
        return f"http{status}"
    if "ReadTimeout" in e:
        return "read_to"
    if "ConnectTimeout" in e:
        return "conn_to"
    if "gaierror" in e or "NameResolution" in e or "getaddrinfo" in e:
        return "dns"
    if "Reset" in e or "RemoteDisconnected" in e or "Aborted" in e:
        return "reset"
    return "other"


def load(tag):
    req = pd.read_csv(os.path.join(RES, f"{tag}_req.csv"))
    req["status"] = pd.to_numeric(req["status"], errors="coerce").fillna(0).astype(int)
    req["cls"] = [classify(s, e) for s, e in zip(req["status"], req["error"])]
    req["ok"] = req["cls"].eq("ok")
    req["lat"] = pd.to_numeric(req["latency_ms"], errors="coerce").astype(float)
    req["lat30"] = req["lat"].where(req["ok"], TIMEOUT_MS)
    req["t"] = pd.to_numeric(req["t_rel"], errors="coerce").astype(float)
    req["done"] = req["t"] + req["lat"] / 1000.0
    req["fixed"] = req["ok"] & req["lat"].between(FIXED_LO, FIXED_HI)
    t0 = float((req["send_epoch"] - req["t"]).median())
    rep = pd.read_csv(os.path.join(RES, f"{tag}_replicas.csv")).apply(pd.to_numeric, errors="coerce")
    rep = rep.dropna(subset=["epoch"]).sort_values("epoch").reset_index(drop=True)
    zeros = int((rep["replicas"] == 0).sum())
    if tag.startswith("C"):  # az CLI occasionally returns nothing, logged as 0
        for c in ("replicas", "ready"):
            rep[c] = rep[c].replace(0, np.nan).ffill().bfill()
    rep["ready"] = rep["ready"].fillna(rep["replicas"])
    rep["t"] = rep["epoch"] - t0
    return req, rep, zeros


def reps_at(rep, t):
    s = rep[rep["t"] <= t]
    if s.empty:
        return np.nan, np.nan
    return float(s["replicas"].iloc[-1]), float(s["ready"].iloc[-1])


def spearman(a, b):
    a, b = pd.Series(np.asarray(a, float)), pd.Series(np.asarray(b, float))
    if len(a) < 3:
        return np.nan
    return float(np.corrcoef(a.rank(), b.rank())[0, 1])


def inversions(send, done):
    send, done = np.asarray(send, float), np.asarray(done, float)
    n = len(send)
    if n < 3:
        return np.nan
    d = done[np.argsort(send, kind="stable")]
    i, j = np.triu_indices(n, 1)
    return float((d[i] > d[j]).mean())


def scale_events(rep):
    w = rep[(rep["t"] >= -5) & (rep["t"] <= DUR + 5)]
    ev, prev = [], None
    for t, r, d in zip(w["t"], w["replicas"], w["ready"]):
        if (r, d) != prev:
            ev.append(f"{t:.0f}:{r:.0f}/{d:.0f}")
            prev = (r, d)
    return " ".join(ev)


def provisioning_lags(rep):
    t, r, d = rep["t"].to_numpy(), rep["replicas"].to_numpy(), rep["ready"].to_numpy()
    res = []
    for i in range(1, len(r)):
        if r[i] > r[i - 1] and 0 <= t[i] <= DUR:
            j = np.where(d[i:] >= r[i])[0]
            lag = t[i + j[0]] - t[i] if len(j) else np.nan
            res.append(f"{r[i-1]:.0f}->{r[i]:.0f}@{t[i]:.0f}s ready+{lag:.1f}s")
    return " ".join(res) or "none"


def burst_metrics(req, rep):
    m = {}
    pre = rep[rep["t"] < T1]
    base_rep = pre["replicas"].iloc[-1] if len(pre) else 1
    post = rep[(rep["t"] >= T1) & (rep["t"] <= DUR)]
    up = post[post["replicas"] > base_rep]
    m["react_s"] = up["t"].iloc[0] - T1 if len(up) else np.nan
    mx = post["replicas"].max() if len(post) else np.nan
    m["max_rep"] = mx
    m["to_max_s"] = post.loc[post["replicas"] >= mx, "t"].iloc[0] - T1 if len(post) else np.nan
    base_p50 = req.loc[(req["t"] < T1) & req["ok"], "lat"].median()
    m["base_p50"] = base_p50
    thr = max(2000.0, 3.0 * base_p50)
    edges = np.arange(T1, T1 + T2 + 60.0, 5.0)
    p90 = [req.loc[(req["t"] >= a) & (req["t"] < a + 5), "lat30"].quantile(0.9) for a in edges]
    m["recover_s"] = next((edges[k] - T1 for k in range(len(edges) - 2)
                           if all(x <= thr for x in p90[k:k + 3])), np.nan)
    burst = req[(req["t"] >= T1) & (req["t"] < T1 + T2)]
    slow = burst[(burst["lat30"] > SLOW_MS) & ~burst["fixed"] & ~burst["cls"].isin(["conn_to", "dns"])]
    m["last_slow_send_s"] = slow["t"].max() - T1 if len(slow) else np.nan
    slow_ok = slow[slow["ok"]]
    m["drain_end_after_max_s"] = slow_ok["done"].max() - (T1 + m["to_max_s"]) if len(slow_ok) else np.nan
    r = m["react_s"]
    if r == r and r >= 5:
        w = req[(req["t"] >= T1) & (req["t"] < T1 + r)]
        okw = w[w["ok"] & ~w["fixed"]]
        m["W_n"] = len(w)
        m["W_fast_pct"] = 100.0 * (w["ok"] & (w["lat"] < 3000)).mean()
        m["W_fail_pct"] = 100.0 * (~w["ok"]).mean()
        m["W_spearman"] = spearman(okw["t"], okw["done"])
        m["W_inversion_frac"] = inversions(okw["t"], okw["done"])
    return m


def timeline(req, rep, a, b, step):
    rows = []
    for s in np.arange(a, b, step):
        g = req[(req["t"] >= s) & (req["t"] < s + step)]
        okg = g[g["ok"]]
        rr, rd = reps_at(rep, s + step)
        rows.append(dict(
            t=int(s), sent=len(g), ok=len(okg),
            rto=int((g["cls"] == "read_to").sum()),
            cto=int((g["cls"] == "conn_to").sum()),
            h5xx=int(g["cls"].str.startswith("http5").sum()),
            oth=int(g["cls"].isin(["dns", "reset", "other"]).sum() + g["cls"].str.startswith("http4").sum()),
            fix15=int(g["fixed"].sum()),
            p50=okg["lat"].median(),
            p95=g["lat30"].quantile(0.95) if len(g) else np.nan,
            max_ok=okg["lat"].max(),
            done=int((req["ok"] & (req["done"] >= s) & (req["done"] < s + step)).sum()),
            rep=rr, ready=rd))
    df = pd.DataFrame(rows)
    for c in ("p50", "p95", "max_ok", "rep", "ready"):
        df[c] = df[c].round().astype("Int64")
    return df


def latency_modes(req):
    s = req.loc[req["ok"] & (req["lat"] > SLOW_MS), "lat"]
    if s.empty:
        return "none above 5 s"
    vc = ((s / 250).round() * 250).astype(int).value_counts()
    vc = vc[vc >= 3].head(6)
    return ", ".join(f"{k}ms x{v}" for k, v in vc.items()) if len(vc) else "no repeated value"


# ---------------------------------------------------------------- sections
def s_outcomes(data):
    named = ["ok", "read_to", "conn_to", "http502", "dns", "reset"]
    rows = []
    for tag, (req, rep, zeros) in data.items():
        c = req["cls"].value_counts()
        rows.append(dict(run=tag, n=len(req), ok=int(c.get("ok", 0)), read_to=int(c.get("read_to", 0)),
                         conn_to=int(c.get("conn_to", 0)), http502=int(c.get("http502", 0)),
                         dns=int(c.get("dns", 0)), reset=int(c.get("reset", 0)),
                         other=int(c[[k for k in c.index if k not in named]].sum()),
                         fixed15=int(req["fixed"].sum()),
                         rep_sample_s=float(np.round(np.median(np.diff(rep["t"])), 1)),
                         rep_zero_samples=zeros))
    out(pd.DataFrame(rows))


def s_windows(data):
    rows = []
    for tag, (req, rep, _) in data.items():
        for cls, g in req[~req["ok"]].groupby("cls"):
            rows.append(dict(run=tag, cls=cls, n=len(g),
                             first_send_t=float(np.round(g["t"].min(), 1)),
                             last_send_t=float(np.round(g["t"].max(), 1)),
                             lat_min=float(np.round(g["lat"].min())), lat_max=float(np.round(g["lat"].max()))))
    out(pd.DataFrame(rows) if rows else "no failures")


def s_burst(data):
    out("# react = first replica increase; to_max = max replicas reached; recover = first 5-s send bin from which "
        "p90 (failures at 30 s) stays <= max(2 s, 3x base p50) for 15 s; last_slow_send = last burst send with "
        ">5 s latency or failure (fixed15, connect timeouts and DNS excluded); drain_end_after_max = last completion "
        "of such a slow success minus the time max replicas was reached; W = sends in [onset, onset+react]. "
        "All times in s relative to burst onset.")
    rows = []
    for tag, (req, rep, _) in data.items():
        if "_burst_" in tag:
            m = burst_metrics(req, rep)
            rows.append({"run": tag, **{k: (np.round(v, 2) if isinstance(v, (float, np.floating)) else v)
                                        for k, v in m.items()}})
    out(pd.DataFrame(rows))


def s_scale(data):
    for tag, (req, rep, _) in data.items():
        out(f"{tag}: events {scale_events(rep)}")
        if not tag.startswith("C"):
            out(f"{tag}: lags {provisioning_lags(rep)}")


def s_modes(data):
    for tag, (req, rep, _) in data.items():
        ct = req.loc[req["cls"] == "conn_to", "lat"]
        ctxt = f"conn_to latency {ct.min():.0f}-{ct.max():.0f} ms" if len(ct) else "no conn_to"
        out(f"{tag}: {latency_modes(req)} | {ctxt}")


def s_goodput(data, unl):
    out("# unloaded p50 per variant (median of base1 p50 over burst runs): "
        + ", ".join(f"{k}={v:.0f} ms" for k, v in unl.items()))
    rows = []
    for tag, (req, rep, _) in data.items():
        rel_ms = 3.0 * unl.get(tag[0], np.nan)
        for ph, g in req.groupby("phase", sort=False):
            rows.append(dict(run=tag, phase=ph, n=len(g),
                             gp_1s=float(np.round(100 * (g["ok"] & (g["lat"] <= 1000)).mean(), 1)),
                             gp_2s=float(np.round(100 * (g["ok"] & (g["lat"] <= 2000)).mean(), 1)),
                             gp_3x_unloaded=float(np.round(100 * (g["ok"] & (g["lat"] <= rel_ms)).mean(), 1)),
                             slo_3x_ms=float(np.round(rel_ms))))
    out(pd.DataFrame(rows))


def s_timelines(data):
    out("# sent/ok by send time; rto/cto/h5xx/oth = read timeouts, connect timeouts, 5xx, other errors; "
        "p50 of successes; p95 with failures at 30 s; done = successful completions in the bin; "
        "rep/ready = replicas at bin end")
    for tag, (req, rep, _) in data.items():
        if "_burst_" in tag:
            out(f"\n### {tag} (5-s bins, t=170-420)")
            out(timeline(req, rep, 170, 420, 5))
    for tag, (req, rep, _) in data.items():
        if "_steady_" in tag:
            out(f"\n### {tag} (30-s bins)")
            out(timeline(req, rep, 0, 600, 30))


def s_cold(unl):
    for v in "BC":
        f = os.path.join(RES, f"cold_{v}.csv")
        if os.path.exists(f):
            c = pd.read_csv(f)
            out(f"cold_{v}: total_s median {c['total_s'].median():.2f} "
                f"[{c['total_s'].min():.2f}-{c['total_s'].max():.2f}], connect_s median "
                f"{c['connect_s'].median():.3f}, warm unloaded p50 {unl.get(v, np.nan) / 1000:.2f} s")


def s_payload():
    imgs = glob.glob(os.path.join("coco128", "coco128", "images", "train2017", "*.jpg"))
    if not imgs:
        out("COCO128 images not found at coco128/coco128/images/train2017")
        return
    kb = pd.Series([os.path.getsize(f) for f in imgs]) / 1024.0
    q = kb.quantile([0, .25, .5, .75, 1]).round(0).tolist()
    out(f"{len(kb)} images, KB min/p25/median/p75/max = {q}, mean {kb.mean():.0f}")


def safe(title, fn, *args):
    out(f"\n## {title}")
    try:
        fn(*args)
    except Exception as e:
        out(f"!! section failed: {e!r}")


def main():
    os.makedirs(OUT, exist_ok=True)
    tags = sorted(os.path.basename(f)[:-8] for f in glob.glob(os.path.join(RES, "*_req.csv")))
    tags = [t for t in tags if re.match(r"^[ABC]_(burst|steady)_r\d+$", t)]
    out(f"# evidence | python {platform.python_version()} | pandas {pd.__version__} | numpy {np.__version__}")
    out(f"# runs ({len(tags)}): {' '.join(tags)}")
    out("# t = seconds since Locust T0. Burst runs: base1 0-180 s, burst 180-360 s, base2 360-600 s.")
    data = {}
    for tag in tags:
        try:
            data[tag] = load(tag)
        except Exception as e:
            out(f"!! could not load {tag}: {e!r}")
    unl = {}
    for v in "ABC":
        vals = [d[0].loc[(d[0]["t"] < T1) & d[0]["ok"], "lat"].median()
                for t, d in data.items() if t.startswith(v + "_burst")]
        unl[v] = float(np.nanmedian(vals)) if vals else np.nan
    safe("1. Outcome taxonomy per run", s_outcomes, data)
    safe("2. Send-time window of each failure class", s_windows, data)
    safe("3. Burst dynamics", s_burst, data)
    safe("4. Replica changes (t:replicas/ready) and provisioning lag to ready", s_scale, data)
    safe("5. Repeated latency values above 5 s (250-ms bins) and connect-timeout latencies", s_modes, data)
    safe("6. Goodput: % of requests that succeeded within the SLO, per phase", s_goodput, data, unl)
    safe("7. Timelines", s_timelines, data)
    safe("8. Cold start from zero vs warm unloaded p50", s_cold, unl)
    safe("9. Request payload (COCO128 image sizes)", s_payload)
    path = os.path.join(OUT, "bundle_4_evidence.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(LINES) + "\n")
    print(f"wrote {path} ({os.path.getsize(path) // 1024} KB)")


if __name__ == "__main__":
    main()