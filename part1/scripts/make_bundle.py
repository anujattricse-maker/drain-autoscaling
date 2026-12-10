"""
make_bundle.py
Packs code, configuration, pilot history and compact request logs into plain-text
bundles for review. Read-only: it never modifies project files.

Run from the project root with the venv active:
    python make_bundle.py
Writes to bundle_out/:
    bundle_1_code.txt     source code, configs, pip freeze, model folder listing
    bundle_2_history.txt  file inventory, pilot results, watch logs, filtered Locust logs
    bundle_3_raw.txt      compact request logs and replica series for RAW_RUNS
Bundles larger than PART_LIMIT characters are split into _part1, _part2, ...
"""
import datetime as dt
import os
import platform
import re
import subprocess
import sys

import pandas as pd

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "bundle_out")
PART_LIMIT = 350_000
RAW_RUNS = ["A_burst_r1", "B_burst_r1"]
OWN = {"make_bundle.py", "extract_evidence.py", "azure_snapshot.py"}
NEVER = {"venv", ".venv", "env", "__pycache__", ".git", "node_modules", "bundle_out", ".ipynb_checkpoints"}
CODE_EXT = {".py", ".ps1", ".sh", ".bat", ".yaml", ".yml", ".json", ".toml", ".cfg", ".ini",
            ".md", ".tex", ".bib", ".cls", ".sty", ".ipynb"}
GUID = re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b")
SECRET = re.compile(r"(?i)\b(password|passwd|secret|accountkey|sharedaccesskey|apikey|api_key|token|sig)(\s*[:=]\s*)(\S+)")
TS_LINE = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2}\s*$")


def redact(s):
    s = GUID.sub("<GUID>", s)
    return SECRET.sub(lambda m: m.group(1) + m.group(2) + "<REDACTED>", s)


def rel(p):
    return os.path.relpath(p, ROOT).replace("\\", "/")


def cap(s, n):
    return s if len(s) <= n else s[:n] + f"\n<<truncated, {len(s) - n} more characters>>"


def read(p, limit=None):
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            s = f.read()
    except OSError as e:
        return f"<<unreadable: {e}>>"
    if limit and len(s) > limit:
        head, tail = int(limit * 0.7), int(limit * 0.3)
        s = s[:head] + f"\n<<{len(s) - head - tail} characters omitted>>\n" + s[-tail:]
    return redact(s)


def walk(top=ROOT, skip=lambda d: False):
    for d, dirs, fs in os.walk(top):
        dirs[:] = sorted(x for x in dirs if x not in NEVER and not skip(x))
        for f in sorted(fs):
            yield os.path.join(d, f)


class Bundle:
    def __init__(self, name):
        self.name, self.parts, self.cur, self.size = name, [], [], 0

    def add(self, title, body):
        block = f"\n===== {title} =====\n{body.rstrip()}\n"
        if self.cur and self.size + len(block) > PART_LIMIT:
            self.parts.append("".join(self.cur))
            self.cur, self.size = [], 0
        self.cur.append(block)
        self.size += len(block)

    def write(self):
        if self.cur:
            self.parts.append("".join(self.cur))
        made = []
        for i, text in enumerate(self.parts, 1):
            fn = self.name + ("" if len(self.parts) == 1 else f"_part{i}") + ".txt"
            with open(os.path.join(OUT, fn), "w", encoding="utf-8") as f:
                f.write(text)
            made.append(f"{fn} ({len(text) // 1024} KB)")
        return made


# ---------------------------------------------------------------- bundle 1: code
def bundle_code():
    b = Bundle("bundle_1_code")
    try:
        freeze = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True,
                                text=True, timeout=180).stdout
    except Exception as e:
        freeze = f"pip freeze failed: {e!r}"
    b.add("ENVIRONMENT", f"python {sys.version.split()[0]}  {platform.platform()}\n{freeze}")
    data_dirs = lambda d: d.lower().startswith("results") or d.lower() in {"coco128", "figures", "clip-onnx"}
    for p in walk(skip=data_dirs):
        name = os.path.basename(p)
        low = name.lower()
        if name in OWN:
            continue
        if (os.path.splitext(low)[1] in CODE_EXT or low in {"dockerfile", ".dockerignore"}
                or low.startswith("requirements")):
            b.add(rel(p), read(p, limit=60_000))
    onnx = os.path.join(ROOT, "clip-onnx")
    if os.path.isdir(onnx):
        listing = [f"{rel(p)}  {os.path.getsize(p) / 1e6:.2f} MB" for p in walk(onnx)]
        b.add("clip-onnx folder listing (binaries not included)", "\n".join(listing))
    return b.write()


# ---------------------------------------------------------------- bundle 2: history
def compress_watch(text):
    blocks, ts, cur = [], None, []
    for line in text.splitlines():
        if TS_LINE.match(line):
            blocks.append((ts, cur))
            ts, cur = line.strip(), []
        else:
            cur.append(line.rstrip())
    blocks.append((ts, cur))
    res, prev, rep, last = [], None, 0, None
    for ts, body in blocks:
        body = "\n".join(body).strip()
        if ts is None and not body:
            continue
        if body == prev:
            rep, last = rep + 1, ts
            continue
        if rep:
            res.append(f"   (same for {rep} more samples, until {last})")
        res += [ts or "(before first timestamp)", body]
        prev, rep = body, 0
    if rep:
        res.append(f"   (same for {rep} more samples, until {last})")
    return "\n".join(res)


def filter_log(text):
    keep, pool = [], []
    for line in text.splitlines():
        if "Connection pool is full" in line:
            m = re.search(r"\[(\d{4}-\d\d-\d\d [\d:,]+)\]", line)
            pool.append(m.group(1) if m else "?")
        elif line.strip().startswith("+") or " char:" in line:
            continue  # PowerShell NativeCommandError noise
        else:
            keep.append(line)
    if pool:
        keep.insert(0, f"[filtered] {len(pool)} urllib3 'Connection pool is full' warnings, "
                       f"first {pool[0]}, last {pool[-1]}")
    return "\n".join(keep)


def stats_line(p):
    try:
        d = pd.read_csv(p)
        a = d[d["Name"] == "Aggregated"].iloc[0]
        return (f"{rel(p)}: n={a['Request Count']} fail={a['Failure Count']} "
                f"rps={float(a['Requests/s']):.2f} p50={a['50%']} p95={a['95%']} "
                f"p99={a['99%']} max={float(a['Max Response Time']):.0f}")
    except Exception as e:
        return f"{rel(p)}: <<{type(e).__name__}>>"


def has_rows(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return sum(1 for _ in f) > 1
    except OSError:
        return False


def bundle_history():
    b = Bundle("bundle_2_history")
    rows = []
    for p in walk(skip=lambda d: d.lower() == "coco128"):
        st = os.stat(p)
        rows.append((st.st_mtime, st.st_size, rel(p)))
    rows.sort()
    inv = "\n".join(f"{dt.datetime.fromtimestamp(m):%Y-%m-%d %H:%M}  {s / 1024:10.1f} KB  {r}"
                    for m, s, r in rows)
    coco_dir = os.path.join(ROOT, "coco128")
    coco = list(walk(coco_dir)) if os.path.isdir(coco_dir) else []
    inv += f"\n(coco128/: {len(coco)} files, {sum(os.path.getsize(p) for p in coco) / 1e6:.1f} MB, not listed)"
    b.add("FILE INVENTORY sorted by modification time (mtime, size, path)", inv)

    stats, fails, other = [], [], []
    for _, _, r in rows:
        p, n = os.path.join(ROOT, r), os.path.basename(r)
        if n.endswith("_stats.csv"):
            stats.append(stats_line(p))
        elif n.endswith(("_failures.csv", "_exceptions.csv")) and has_rows(p):
            fails.append(f"--- {r}\n{read(p, limit=1500)}")
        elif n.endswith("_meta.txt") or (n.startswith("cold_") and n.endswith(".csv")):
            other.append(f"--- {r}\n{read(p, limit=2000)}")
        elif n.endswith(".err") and os.path.getsize(p) > 0:
            other.append(f"--- {r} (last 800 characters)\n{read(p)[-800:]}")
    b.add("AGGREGATED LOCUST STATS for every *_stats.csv (pilots, backups, main runs)", "\n".join(stats))
    b.add("NON-EMPTY FAILURE AND EXCEPTION FILES", "\n".join(fails))
    b.add("META, COLD-START AND STDERR FILES", "\n".join(other))

    for _, _, r in rows:
        p, n = os.path.join(ROOT, r), os.path.basename(r)
        if n.startswith("watch_") and n.endswith(".txt"):
            b.add(f"{r} (identical consecutive samples collapsed)", cap(compress_watch(read(p)), 6000))
        elif n.endswith("_locust.log"):
            b.add(f"{r} (filtered)", cap(filter_log(read(p)), 6000))
    for r in ("results_table.csv", "results_phase_table.csv", "phase_table.csv"):
        p = os.path.join(ROOT, r)
        if os.path.exists(p):
            b.add(r, read(p, limit=8000))
    return b.write()


# ---------------------------------------------------------------- bundle 3: raw
def short(status, err):
    if status:
        return str(status)
    e = err if isinstance(err, str) else ""
    for key, code in (("ReadTimeout", "RT"), ("ConnectTimeout", "CT"), ("gaierror", "DNS"), ("Reset", "RST")):
        if key in e:
            return code
    return "ERR:" + e[:16]


def bundle_raw():
    b = Bundle("bundle_3_raw")
    for tag in RAW_RUNS:
        rp = os.path.join(ROOT, "results", f"{tag}_req.csv")
        pp = os.path.join(ROOT, "results", f"{tag}_replicas.csv")
        if not os.path.exists(rp):
            b.add(tag, "<<missing>>")
            continue
        d = pd.read_csv(rp)
        st = pd.to_numeric(d["status"], errors="coerce").fillna(0).astype(int)
        t0 = float((d["send_epoch"] - d["t_rel"]).median())
        body = [f"# t0_epoch={t0:.3f}; t = seconds since Locust T0; burst phase 180-360 s",
                "# st = HTTP status, or RT read timeout, CT connect timeout, DNS, RST reset",
                "t,lat_ms,st"]
        body += [f"{float(t):.2f},{float(l):.0f},{short(s, e)}"
                 for t, l, s, e in zip(d["t_rel"], d["latency_ms"], st, d["error"])]
        b.add(f"{tag}_req (compact)", "\n".join(body))
        if os.path.exists(pp):
            r = pd.read_csv(pp).apply(pd.to_numeric, errors="coerce").dropna(subset=["epoch"])
            body = ["t,replicas,ready"] + [f"{e - t0:.1f},{rr:.0f},{rd:.0f}"
                                           for e, rr, rd in zip(r["epoch"], r["replicas"], r["ready"])]
            b.add(f"{tag}_replicas (t relative to t0)", "\n".join(body))
    return b.write()


def main():
    os.makedirs(OUT, exist_ok=True)
    made = bundle_code() + bundle_history() + bundle_raw()
    print("Written to bundle_out/:")
    for m in made:
        print("   ", m)


if __name__ == "__main__":
    main()