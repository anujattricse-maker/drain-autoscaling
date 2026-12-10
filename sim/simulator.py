#!/usr/bin/env python3
"""
sim/simulator.py: calibrated discrete-event simulator for an autoscaled CPU inference endpoint.

  python sim/simulator.py validate --seeds 30        baselines vs the Part I Azure runs
  python sim/simulator.py matrix   --seeds 30        all policies x workloads x seeds
  python sim/simulator.py all      --seeds 30 --workers 4

Calibration (every constant is measured in Part I):
  * Each replica is a FIFO single server: the async handler runs ONNX inference without
    yielding, and all A runs show Spearman 1.00 between send and completion order.
  * 5.1 completions/s per replica during single-replica overload -> mean service 0.196 s.
  * Clients time out after 30 s and replicas never learn about it (no cancellation).
  * Provisioning delay desired->ready: 6-7 s, 10-11 s for some 4th/5th pods.
  * HPA: CPU metric refreshed every 60 s (steps 60-62 s apart), 15-s sync, CPU saturates
    at limit/request = 2.0, 300-s downscale stabilization.
  * KEDA HTTP add-on: request rate over a 60-s window, target 3 req/s per replica.
  * ACA: concurrency target 2, 30-s polling, 300-s cooldown.
Arrivals, service times and network delays depend only on the seed (common random numbers),
so every policy sees exactly the same requests.
"""
import argparse
import bisect
import heapq
import math
import os
import random
import zlib
from collections import deque

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "sim", "out")
GEN = os.path.join(ROOT, "paper", "generated")
FIG = os.path.join(ROOT, "paper", "figures")

DUR, TIMEOUT, SLO, UNLOADED = 600.0, 30.0, 2.0, 0.37
SVC_MEAN, SVC_CV = 0.196, 0.25
NET = {"A": 0.17, "B": 0.17, "C": 0.58}       # client-path overhead = unloaded p50 - service time
NET_SIGMA = 0.15
PROV = [6, 7, 7, 7, 7, 10, 11]                 # desired -> ready (s) on AKS with the image cached
N_MIN, N_MAX = 1, 5
CPU_RATIO = 2.0                                # CPU limit / request (500m / 250m)
NODE_USD_H = 0.0896 + 19.71 / 730              # B2s_v2 + P10 OS disk, Central India list prices
REPLICA_USD_S = 0.125 * NODE_USD_H / 3600      # pod-attributable: 0.25 of a 2-vCPU node
DISPATCHER_EQ = 0.2                            # dispatcher 50m request = 0.2 replica-equivalents
STRESS = {"burst": [(180, 360)], "high": [(180, 360)], "ramp": [(180, 360)], "spike": [(180, 240)],
          "double": [(120, 210), (330, 420)], "steady": [(0, 600)]}


# ----------------------------------------------------------------------------- workload
def workload(pattern, seed):
    rng = random.Random(1000 + seed)
    stress = STRESS.get(pattern)
    if pattern == "burst":
        f = lambda t: 10.0 if 180 <= t < 360 else 1.0
    elif pattern == "high":
        f = lambda t: 15.0 if 180 <= t < 360 else 1.0
    elif pattern == "spike":                   # 30 req/s exceeds the 25.5 req/s of 5 replicas
        f = lambda t: 30.0 if 180 <= t < 240 else 1.0
    elif pattern == "double":
        f = lambda t: 10.0 if (120 <= t < 210 or 330 <= t < 420) else 1.0
    elif pattern == "ramp":
        f = lambda t: 1.0 + 9.0 * min(1.0, (t - 180) / 120.0) if 180 <= t < 360 else 1.0
    elif pattern == "steady":
        f = lambda t: 3.7
    elif pattern == "mmpp":                    # 2-state Markov-modulated Poisson process
        segs, t, hi = [], 0.0, False
        while t < DUR:
            d = rng.expovariate(1 / 40.0 if hi else 1 / 90.0)
            segs.append((t, min(DUR, t + d), 8.0 if hi else 1.0))
            t, hi = t + d, not hi
        f = lambda x: next(r for a, b, r in segs if a <= x < b)
        stress = [(a, b) for a, b, r in segs if r > 1.0] or [(0, DUR)]
    else:
        raise ValueError(pattern)
    times, t = [], 0.0
    while True:                                # thinning with a 30 req/s envelope
        t += rng.expovariate(30.0)
        if t >= DUR:
            return times, stress
        if rng.random() < f(t) / 30.0:
            times.append(t)


class Req:
    __slots__ = ("t", "s", "net", "arr", "t_end", "out")

    def __init__(self, t, s, net):
        self.t, self.s, self.net, self.arr = t, s, net, t + net / 2
        self.t_end, self.out = None, None

    def latency(self):
        return TIMEOUT if self.out == "timeout" else self.t_end + self.net / 2 - self.t


def make_requests(pattern, seed, variant="A"):
    times, stress = workload(pattern, seed)
    rng, k = random.Random(5000 + seed), 1.0 / SVC_CV ** 2
    reqs = [Req(t, rng.gammavariate(k, SVC_MEAN / k), NET[variant] * math.exp(rng.gauss(0, NET_SIGMA)))
            for t in times]
    return reqs, stress


# ----------------------------------------------------------------------------- system
class Replica:
    def __init__(self, rid, t_create, delay):
        self.id, self.t_create, self.t_ready = rid, t_create, t_create + delay
        self.ready, self.accepting, self.t_removed = False, True, None
        self.q, self.cur, self.busy_since, self.ivals, self.last_done = deque(), None, None, [], -1.0

    def work(self):
        return len(self.q) + (self.cur is not None)

    def busy_between(self, a, b, now):
        tot = 0.0
        for s, e in reversed(self.ivals):
            if e <= a:
                break
            tot += max(0.0, min(e, b) - max(s, a))
        if self.cur is not None:
            tot += max(0.0, min(now, b) - max(self.busy_since, a))
        return tot


class Sim:
    def __init__(self, reqs, pol, seed, n0=1):
        self.reqs, self.pol, self.rng = reqs, pol, random.Random(9000 + seed)
        self.ev, self.seq, self.now = [], 0, 0.0
        self.reps, self.nid, self.rr = [], 0, 0
        self.cq, self.held, self.arr_times = deque(), deque(), []
        self.s_hat, self.dprov_hat = 0.2, 10.0
        self.infl = self.infl_max = 0
        self.wasted, self.actions, self.ups, self.trace = 0.0, 0, [], []
        for _ in range(n0):
            self.new_replica(-100.0, 0.0).ready = True
        for r in reqs:
            self.push(r.arr, 0, r)
        self.push(pol.first_tick, 3, None)
        self.push(0.0, 4, None)

    def push(self, t, kind, obj):
        heapq.heappush(self.ev, (t, self.seq, kind, obj))
        self.seq += 1

    def new_replica(self, t, delay):
        p = Replica(self.nid, t, delay)
        self.nid += 1
        self.reps.append(p)
        return p

    def alive(self):
        return [p for p in self.reps if p.accepting and p.t_removed is None]

    def ready_reps(self):
        return [p for p in self.alive() if p.ready]

    def backlog(self):
        if self.pol.route == "central":
            return len(self.cq) + sum(p.cur is not None for p in self.reps if p.t_removed is None)
        return sum(p.work() for p in self.reps if p.t_removed is None) + len(self.held)

    def count_arr(self, a, b):
        return bisect.bisect_left(self.arr_times, b) - bisect.bisect_left(self.arr_times, a)

    def run(self):
        while self.ev:
            t, _, kind, obj = heapq.heappop(self.ev)
            if t > DUR + 120:
                break
            self.now = t
            if kind == 0:
                self.on_arrival(obj)
            elif kind == 1:
                self.on_done(obj)
            elif kind == 2:
                self.on_ready(obj)
            elif kind == 3 and t <= DUR:
                target = self.pol.tick(self, t)
                if target is not None:
                    self.set_target(target)
                self.push(t + self.pol.period, 3, None)
            elif kind == 4 and t <= DUR:
                self.trace.append((t, len(self.alive()), len(self.ready_reps()), self.backlog()))
                self.push(t + 1.0, 4, None)
        for r in self.reqs:
            if r.out is None:
                r.out = "timeout"
        return self

    def close(self, r, out):
        r.out, r.t_end = out, self.now
        self.infl -= 1

    def on_arrival(self, r):
        self.arr_times.append(self.now)
        self.infl += 1
        self.infl_max = max(self.infl_max, self.infl)
        if self.pol.route != "central":
            self.route(r)
        elif self.pol.admission and self.should_reject():
            self.close(r, "rejected")
        else:
            self.cq.append(r)
            self.dispatch()

    def route(self, r):
        reps = self.ready_reps()
        if not reps:
            self.held.append(r)
            return
        if self.pol.route == "random":         # L4: kube-proxy picks a pod per new connection
            p = self.rng.choice(reps)
        else:                                  # proxy round robin
            p, self.rr = reps[self.rr % len(reps)], self.rr + 1
        p.q.append(r)
        if p.cur is None:
            self.start(p, p.q.popleft())

    def start(self, p, r):
        p.cur, p.busy_since = r, self.now
        self.push(self.now + r.s, 1, p)

    def on_done(self, p):
        r = p.cur
        p.ivals.append((p.busy_since, self.now))
        p.cur, p.last_done = None, self.now
        self.s_hat = 0.95 * self.s_hat + 0.05 * r.s
        if self.now + r.net / 2 - r.t <= TIMEOUT:
            self.close(r, "ok")
        else:                                  # zombie: computed after the client gave up
            self.close(r, "timeout")
            self.wasted += r.s
        if self.pol.route == "central":
            self.dispatch()
        elif p.q:
            self.start(p, p.q.popleft())
        if not p.accepting and p.cur is None and not p.q and p.t_removed is None:
            p.t_removed = self.now

    def should_reject(self):
        n = max(1, len(self.ready_reps()))
        return len(self.cq) * self.s_hat / n + self.s_hat > self.pol.d_adm

    def dispatch(self):
        while self.cq:
            free = [p for p in self.ready_reps() if p.cur is None]
            if not free:
                return
            r = self.cq.popleft()
            if self.now + r.net / 2 >= r.t + TIMEOUT:            # client already disconnected
                self.close(r, "timeout")
            elif self.pol.expiry and self.now + self.s_hat + r.net / 2 > r.t + TIMEOUT - 1.0:
                self.close(r, "expired")                         # cannot finish in time: fail fast
            else:
                self.start(min(free, key=lambda x: x.last_done), r)

    def on_ready(self, p):
        if p.t_removed is not None:
            return
        p.ready = True
        self.dprov_hat = 0.7 * self.dprov_hat + 0.3 * (p.t_ready - p.t_create)
        if self.pol.route == "central":
            self.dispatch()
        else:
            while self.held:
                self.route(self.held.popleft())

    def set_target(self, n):
        n, alive = max(N_MIN, min(N_MAX, int(n))), self.alive()
        if n > len(alive):
            for _ in range(n - len(alive)):
                p = self.new_replica(self.now, self.rng.choice(PROV))
                self.push(p.t_ready, 2, p)
            self.actions += 1
            self.ups.append((self.now, n))
        elif n < len(alive):
            for p in sorted(alive, key=lambda x: (x.ready, x.work()))[: len(alive) - n]:
                p.accepting = False
                if not p.ready or p.work() == 0:
                    p.t_removed = self.now
            self.actions += 1

    def replica_seconds(self):
        return sum(max(0.0, min(DUR, p.t_removed if p.t_removed is not None else DUR) - max(0.0, p.t_create))
                   for p in self.reps)


# ----------------------------------------------------------------------------- policies
class Policy:
    route, admission, expiry, period, d_adm = "random", False, False, 15.0, 25.0

    def __init__(self, rng):
        self.first_tick = rng.uniform(0, self.period)

    def tick(self, sim, now):
        return None


def stabilize(recs, now, desired, cur, window):
    recs.append((now, desired))
    while recs and recs[0][0] < now - window:
        recs.popleft()
    return desired if desired >= cur else min(cur, max(d for _, d in recs))


class Static(Policy):
    def __init__(self, rng, n=5):
        super().__init__(rng)
        self.n = n

    def tick(self, sim, now):
        return self.n


class HPA(Policy):
    def __init__(self, rng, target=0.5, metric_period=60.0, stab=300.0):
        super().__init__(rng)
        self.target, self.mp, self.stab = target, metric_period, stab
        self.next_sample, self.samples, self.recs = rng.uniform(0, metric_period), {}, deque()

    def tick(self, sim, now):
        while self.next_sample <= now:           # metrics pipeline refresh (about 60 s on AKS)
            ts, self.samples = self.next_sample, {}
            for p in sim.alive():
                if p.ready and ts - p.t_ready >= 10.0:
                    a = max(ts - self.mp, p.t_ready)
                    self.samples[p.id] = CPU_RATIO * p.busy_between(a, ts, now) / (ts - a) + 0.01
            self.next_sample += self.mp
        alive = sim.alive()
        vals = [self.samples[p.id] for p in alive if p.id in self.samples]
        if not vals:
            return None
        cur = len(alive)
        ratio = sum(vals) / cur / self.target    # pods without metrics count as 0 for scale-up
        desired = cur if abs(ratio - 1.0) <= 0.1 else math.ceil(cur * ratio)
        desired = min(desired, max(2 * cur, cur + 4))
        return stabilize(self.recs, now, desired, cur, self.stab)


class KedaRate(Policy):
    def __init__(self, rng, target=3.0, window=60.0, poll=15.0, stab=300.0):
        super().__init__(rng)
        self.target, self.window, self.poll, self.stab = target, window, poll, stab
        self.phase, self.recs = rng.uniform(0, poll), deque()

    def tick(self, sim, now):
        last = self.phase + self.poll * math.floor((now - self.phase) / self.poll)
        rate = sim.count_arr(last - self.window, last) / self.window
        cur = len(sim.alive())
        desired = cur if abs(rate / (self.target * cur) - 1.0) <= 0.1 else math.ceil(rate / self.target)
        desired = min(max(1, desired), max(2 * cur, cur + 4))
        return stabilize(self.recs, now, desired, cur, self.stab)


class ACAConc(Policy):
    route, period = "rr", 30.0

    def __init__(self, rng, target=2.0, cooldown=300.0):
        super().__init__(rng)
        self.target, self.cooldown, self.last_up = target, cooldown, 0.0

    def tick(self, sim, now):
        peak, sim.infl_max = sim.infl_max, sim.infl
        desired, cur = max(1, math.ceil(peak / self.target)), len(sim.alive())
        if desired >= cur:
            self.last_up = now
            return desired
        return desired if now - self.last_up >= self.cooldown else None


class KPA(Policy):
    """Knative-like: activator buffering (central queue, concurrency 1) plus KPA panic mode."""
    route, period = "central", 2.0

    def __init__(self, rng, target=0.7, stable=60.0, panic=6.0, threshold=2.0):
        super().__init__(rng)
        self.target, self.stable, self.panic, self.thr = target, stable, panic, threshold
        self.samples, self.panic_until = deque(), -1.0

    def tick(self, sim, now):
        self.samples.append((now, sim.backlog()))
        while self.samples[0][0] < now - self.stable:
            self.samples.popleft()
        stable = sum(c for _, c in self.samples) / len(self.samples)
        recent = [c for t, c in self.samples if t >= now - self.panic]
        d_st = math.ceil(stable / self.target)
        d_pn = math.ceil(sum(recent) / len(recent) / self.target)
        cur = len(sim.alive())
        if d_pn >= self.thr * max(1, len(sim.ready_reps())):
            self.panic_until = now + self.stable
        if now < self.panic_until:
            return max(cur, d_pn)
        return max(d_st, math.ceil(cur / 2.0))


class Drain(Policy):
    period = 2.0

    def __init__(self, rng, route="central", admission=True, expiry=True, backlog=True, hold=True,
                 rho=0.7, d_wait=20.0, d_adm=25.0, beta=6.0, tau=10.0, fast=4.0):
        super().__init__(rng)
        central = route == "central"
        self.route, self.admission, self.expiry = route, admission and central, expiry and central
        self.use_backlog, self.use_hold = backlog, hold
        self.rho, self.d_wait, self.d_adm, self.beta, self.tau, self.fast = rho, d_wait, d_adm, beta, tau, fast
        self.lam, self.idle = 1.0, 0.0

    def tick(self, sim, now):
        dt = self.period
        a = 1.0 - math.exp(-dt / self.tau)
        self.lam = a * sim.count_arr(now - dt, now) / dt + (1 - a) * self.lam
        lam_up = max(self.lam, sim.count_arr(now - self.fast, now) / self.fast)
        mu, d = 1.0 / sim.s_hat, sim.dprov_hat
        n_ready, n_cur, q = len(sim.ready_reps()), len(sim.alive()), sim.backlog()
        if self.use_backlog:                     # size for the backlog expected at readiness
            q_proj = q + max(0.0, lam_up - n_ready * mu) * d
            n_up = math.ceil((lam_up + q_proj / max(2.0, self.d_wait - d)) / (self.rho * mu))
        else:
            n_up = math.ceil(lam_up / (self.rho * mu))
        if n_up > n_cur:
            self.idle = 0.0
            return n_up
        n_need = max(N_MIN, math.ceil(self.lam / (self.rho * mu)))
        queued = len(sim.cq) if self.route == "central" else max(0, q - n_ready)
        if n_need < n_cur and queued == 0:       # ski-rental: hold surplus for beta * d
            self.idle += dt
            if self.idle >= (self.beta * d if self.use_hold else 0.0):
                self.idle = 0.0
                return n_need
        else:
            self.idle = 0.0
        return None


POLICIES = {
    "HPA": lambda g: HPA(g), "KEDA-rate": lambda g: KedaRate(g), "ACA-conc": lambda g: ACAConc(g),
    "KPA-like": lambda g: KPA(g), "Static-5": lambda g: Static(g, 5), "DRAIN": lambda g: Drain(g),
    "DRAIN-noAdm": lambda g: Drain(g, admission=False), "DRAIN-noExp": lambda g: Drain(g, expiry=False),
    "DRAIN-noBacklog": lambda g: Drain(g, backlog=False), "DRAIN-noHold": lambda g: Drain(g, hold=False),
    "DRAIN-L4": lambda g: Drain(g, route="random"),
}
MAIN = ["HPA", "KEDA-rate", "ACA-conc", "KPA-like", "Static-5", "DRAIN"]
ABL = ["DRAIN", "DRAIN-noAdm", "DRAIN-noExp", "DRAIN-noBacklog", "DRAIN-noHold", "DRAIN-L4"]
PATTERNS = ["burst", "double", "ramp", "high", "spike", "mmpp", "steady"]


# ----------------------------------------------------------------------------- metrics
def metrics(sim, reqs, stress, pol):
    lat = np.array([r.latency() for r in reqs])
    out = np.array([r.out for r in reqs])
    t = np.array([r.t for r in reqs])
    ok = out == "ok"
    ins = np.zeros(len(reqs), bool)
    for a, b in stress:
        ins |= (t >= a) & (t < b)
    pct = lambda m: 100.0 * float(m.mean()) if m.size else float("nan")
    qt = lambda x, p: float(np.percentile(x, p)) if x.size else float("nan")
    rs = sim.replica_seconds()
    extra = DISPATCHER_EQ * DUR if pol.route == "central" else 0.0
    m = dict(n=len(reqs), fail_pct=pct(~ok), timeout_pct=pct(out == "timeout"),
             fastfail_pct=pct((out == "rejected") | (out == "expired")),
             gp2=pct(ok & (lat <= SLO)), gp_rel=pct(ok & (lat <= 3 * UNLOADED)),
             gp2_stress=pct(ok[ins] & (lat[ins] <= SLO)), fail_stress=pct(~ok[ins]),
             p95_ok=qt(lat[ok], 95), p99_ok=qt(lat[ok], 99), p95_ok_stress=qt(lat[ok & ins], 95),
             replica_s=rs, replica_s_total=rs + extra, cost_usd=(rs + extra) * REPLICA_USD_S,
             wasted_s=sim.wasted, actions=sim.actions)
    s0 = stress[0][0]
    ups = [(u, n) for u, n in sim.ups if u >= s0]
    m["react_s"] = ups[0][0] - s0 if ups else float("nan")
    m["to_max_s"] = next(u for u, n in ups if n == max(k for _, k in ups)) - s0 if ups else float("nan")
    m["recover_s"] = float("nan")
    if len(stress) == 1 and stress[0] != (0, 600):
        a, b = stress[0]
        lat30, edges, p90 = np.where(ok, lat, TIMEOUT), np.arange(a, b + 60, 5.0), []
        for e in edges:
            sel = (t >= e) & (t < e + 5)
            p90.append(float(np.percentile(lat30[sel], 90)) if sel.any() else float("inf"))
        thr = max(SLO, 3 * UNLOADED)
        m["recover_s"] = next((edges[k] - a for k in range(len(edges) - 2) if max(p90[k:k + 3]) <= thr),
                              float("nan"))
    return m


def run_one(pname, pattern, seed, variant="A"):
    reqs, stress = make_requests(pattern, seed, variant)
    pol = POLICIES[pname](random.Random(seed * 7919 + zlib.crc32(pname.encode())))
    sim = Sim(reqs, pol, seed, n0=5 if pname == "Static-5" else 1).run()
    m = metrics(sim, reqs, stress, pol)
    m.update(policy=pname, pattern=pattern, seed=seed, variant=variant)
    return m, sim


def job(args):
    return run_one(*args)[0]


def run_jobs(jobs, workers):
    if workers > 1:
        from multiprocessing import Pool
        with Pool(workers) as pool:
            return pd.DataFrame(pool.map(job, jobs, chunksize=4))
    return pd.DataFrame([job(j) for j in jobs])


# ----------------------------------------------------------------------------- outputs
def fmt(x, lo, hi, d=1):
    return f"{x:.{d}f} [{lo:.{d}f}, {hi:.{d}f}]"


def write_tex(df, name, caption, label, colfmt, wide=False):
    env = "table*" if wide else "table"
    width = "\\textwidth" if wide else "\\columnwidth"
    body = "\n".join(" & ".join(str(x) for x in row) + r" \\" for row in df.itertuples(index=False))
    tex = [f"\\begin{{{env}}}[t]", "\\centering", f"\\caption{{{caption}}}", f"\\label{{{label}}}",
           "\\scriptsize", "\\setlength{\\tabcolsep}{3pt}", f"\\begin{{adjustbox}}{{max width={width}}}",
           f"\\begin{{tabular}}{{{colfmt}}}", "\\toprule", " & ".join(df.columns) + r" \\", "\\midrule", body,
           "\\bottomrule", "\\end{tabular}", "\\end{adjustbox}", f"\\end{{{env}}}"]
    with open(os.path.join(GEN, name), "w", encoding="utf-8") as f:
        f.write("\n".join(tex) + "\n")


MEASURED = {  # Part I Azure runs: median, min, max over three repetitions
    ("A", "burst"): dict(fail_pct=(8.6, 5.6, 19.1), gp2_stress=(51.8, 50.5, 53.0), p95_ok_stress=(26.6, 25.7, 29.0),
                         react_s=(43, 36, 62), to_max_s=(164, 157, 181), replica_s=(1911, 1889, 1926)),
    ("B", "burst"): dict(fail_pct=(12.7, 9.3, 16.0), gp2_stress=(51.2, 43.2, 62.5), p95_ok_stress=(10.5, 9.3, 15.4),
                         react_s=(25, 19, 33), to_max_s=(63, 61, 68), replica_s=(1713, 1688, 1720)),
    ("C", "burst"): dict(fail_pct=(5.8, 3.7, 11.3), gp2_stress=(78.6, 67.1, 82.5), p95_ok_stress=(4.3, 3.8, 5.7),
                         react_s=(38, 23, 56), to_max_s=(56, 51, 66), replica_s=(2099, 2058, 2102)),
    ("A", "steady"): dict(fail_pct=(0.0, 0.0, 0.0), p95_ok=(0.65, 0.64, 0.89), replica_s=(1573, 1566, 1738)),
    ("B", "steady"): dict(fail_pct=(0.0, 0.0, 0.2), p95_ok=(0.87, 0.84, 1.26), replica_s=(1143, 1139, 1151)),
    ("C", "steady"): dict(fail_pct=(0.1, 0.0, 0.7), p95_ok=(1.04, 0.94, 1.11), replica_s=(2693, 2625, 2695)),
}
VALID = {"A": "HPA", "B": "KEDA-rate", "C": "ACA-conc"}


def validate(seeds, workers):
    df = run_jobs([(VALID[v], p, s, v) for v, p in MEASURED for s in seeds], workers)
    df.to_csv(os.path.join(OUT, "validation_runs.csv"), index=False)
    rows = []
    for (v, p), ref in MEASURED.items():
        g = df[(df.variant == v) & (df.pattern == p)]
        for k, (med, lo, hi) in ref.items():
            x = g[k].dropna()
            s_lo, s_hi = x.quantile(0.1), x.quantile(0.9)
            rows.append({"Variant": v, "Load": p, "Metric": k.replace("_", " "),
                         "Azure median [min, max]": fmt(med, lo, hi), "Sim median [p10, p90]": fmt(x.median(), s_lo, s_hi),
                         "Overlap": "yes" if (s_lo <= hi and s_hi >= lo) else "no"})
    t = pd.DataFrame(rows)
    t.to_csv(os.path.join(OUT, "validation_table.csv"), index=False)
    write_tex(t, "tab_sim_validation.tex", "Simulator validation against the Part I Azure runs. Azure values for B "
              "include interceptor 502 errors that the simulator does not model.", "tab:simval", "lllccc")
    return t


def summary_table(df, policies, patterns, name, caption, label):
    rows = []
    for w in patterns:
        for p in policies:
            g = df[(df.pattern == w) & (df.policy == p)]
            if g.empty:
                continue
            q = lambda c: (g[c].median(), g[c].quantile(0.25), g[c].quantile(0.75))
            rows.append({"Load": w, "Policy": p, "Goodput $\\le$2 s (\\%)": fmt(*q("gp2_stress")),
                         "Fail (\\%)": fmt(*q("fail_stress")), "p99 ok (s)": fmt(*q("p99_ok")),
                         "Replica-s": fmt(*q("replica_s_total"), d=0), "Wasted (s)": fmt(*q("wasted_s"), d=0)})
    t = pd.DataFrame(rows)
    t.to_csv(os.path.join(OUT, name.replace(".tex", ".csv")), index=False)
    write_tex(t, name, caption, label, "llccccc", wide=True)


def paired(df, baselines, patterns):
    rng, rows = np.random.default_rng(0), []
    for w in patterns:
        d = df[df.pattern == w].pivot_table(index="seed", columns="policy", values=["gp2_stress", "replica_s_total"])
        for b in baselines:
            for metric, lab, better in (("gp2_stress", "Goodput (pp)", 1), ("replica_s_total", "Replica-s", -1)):
                x = (d[metric]["DRAIN"] - d[metric][b]).dropna().to_numpy()
                if x.size == 0:
                    continue
                boots = np.median(rng.choice(x, size=(5000, x.size)), axis=1)
                rows.append({"Load": w, "DRAIN vs": b, "Metric": lab,
                             "Median diff [95\\% CI]": fmt(np.median(x), np.percentile(boots, 2.5), np.percentile(boots, 97.5)),
                             "Better / worse seeds": f"{int((better * x > 0).sum())} / {int((better * x < 0).sum())}"})
    t = pd.DataFrame(rows)
    t.to_csv(os.path.join(OUT, "paired.csv"), index=False)
    write_tex(t, "tab_sim_paired.tex", "Paired differences (DRAIN minus baseline) over common-random-number seeds "
              "with bootstrap 95\\% confidence intervals of the median.", "tab:paired", "lllcc")


def fig_tradeoff(df):
    pats = ["burst", "spike", "mmpp", "steady"]
    fig, axes = plt.subplots(1, len(pats), figsize=(13, 3.3))
    for ax, w in zip(axes, pats):
        for p in MAIN:
            g = df[(df.pattern == w) & (df.policy == p)]
            x, y = g.replica_s_total, g.gp2_stress
            ax.errorbar(x.median(), y.median(),
                        xerr=[[x.median() - x.quantile(.25)], [x.quantile(.75) - x.median()]],
                        yerr=[[y.median() - y.quantile(.25)], [y.quantile(.75) - y.median()]],
                        fmt="o", capsize=2, label=p)
        ax.set_title(w)
        ax.set_xlabel("replica-seconds (incl. dispatcher)")
    axes[0].set_ylabel("goodput within 2 s, stress windows (%)")
    axes[-1].legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(os.path.join(FIG, "fig_sim_tradeoff.pdf"))


def fig_timeline():
    fig, axes = plt.subplots(2, 1, figsize=(7, 4.5), sharex=True)
    for p in ("HPA", "KPA-like", "DRAIN"):
        tr = np.array(run_one(p, "burst", 1)[1].trace)
        axes[0].step(tr[:, 0], tr[:, 1], where="post", label=p)
        axes[1].plot(tr[:, 0], tr[:, 3], label=p)
    for ax in axes:
        ax.axvspan(180, 360, color="grey", alpha=0.12)
    axes[0].set_ylabel("replicas")
    axes[1].set_ylabel("requests in system")
    axes[1].set_xlabel("time (s), burst workload, seed 1")
    axes[0].legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(FIG, "fig_sim_timeline.pdf"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["validate", "matrix", "all"])
    ap.add_argument("--seeds", type=int, default=30)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    a = ap.parse_args()
    for d in (OUT, GEN, FIG):
        os.makedirs(d, exist_ok=True)
    seeds = list(range(1, a.seeds + 1))
    if a.mode in ("validate", "all"):
        print(validate(seeds, a.workers).to_string(index=False))
    if a.mode in ("matrix", "all"):
        df = run_jobs([(p, w, s, "A") for p in dict.fromkeys(MAIN + ABL) for w in PATTERNS for s in seeds], a.workers)
        df.to_csv(os.path.join(OUT, "matrix_runs.csv"), index=False)
        summary_table(df, MAIN, ["burst", "spike", "mmpp", "steady"], "tab_sim_main.tex",
                      "Simulated policies on the AKS data path: median [IQR] over seeds, stress windows only.",
                      "tab:simmain")
        summary_table(df, MAIN, PATTERNS, "tab_sim_main_full.tex", "All workloads (median [IQR]).", "tab:simfull")
        summary_table(df, ABL, ["burst", "spike", "mmpp"], "tab_sim_ablation.tex",
                      "DRAIN ablations: median [IQR] over seeds.", "tab:ablation")
        paired(df, ["HPA", "KEDA-rate", "ACA-conc", "KPA-like"], ["burst", "spike", "mmpp", "steady"])
        fig_tradeoff(df)
        fig_timeline()
        print("matrix done:", len(df), "runs")


if __name__ == "__main__":
    main()