#!/usr/bin/env python3
"""
drain/drain.py: DRAIN dispatcher and controller (Deadline-aware Request Admission and backlog-draINing).

Runs as one pod in front of an unmodified service.
  1. Pooled dispatch: one FIFO queue, every ready replica receives one request at a time.
  2. Admission and expiry: HTTP 503 on arrival if the predicted completion exceeds D_ADM, and a request is
     never started if its client has gone or its CLIENT_TIMEOUT deadline cannot be met.
  3. Backlog-drain sizing every TICK s:
       n_up = ceil((lam_up + Bp/H) / (RHO*mu)),  Bp = B + max(0, lam_up - n_ready*mu)*d,  H = max(2, D_WAIT - d)
  4. Ski-rental release: shrink to max(N_MIN, ceil(lam/(RHO*mu))) only after BETA*d s of idle surplus.

Kubernetes mode (default): ready pods from EndpointSlices, scale through the Deployment scale subresource.
Local mode: STATIC_BACKENDS=127.0.0.1:8000,127.0.0.1:8001 and SCALE=0.
Endpoints: POST /predict, GET /healthz, GET /drain/stats
Stdout log lines: wall_time,kind,fields   (kinds: start, tick, pods, scale, drop, error)
"""
import asyncio
import json
import math
import os
import ssl
import time
from collections import deque

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector, web


def _f(name, default):
    return float(os.environ.get(name, default))


def _i(name, default):
    return int(float(os.environ.get(name, default)))


NS = os.environ.get("NAMESPACE", "drain-variant")
DEP = os.environ.get("DEPLOYMENT", "clip-service")
SVC = os.environ.get("SERVICE", "clip-service")
PORT, TARGET_PORT = _i("PORT", 8080), _i("TARGET_PORT", 8000)
STATIC = [b.strip() for b in os.environ.get("STATIC_BACKENDS", "").split(",") if b.strip()]
N_MIN, N_MAX = _i("N_MIN", 1), _i("N_MAX", 5)
TICK, RHO, D_WAIT, D_ADM = _f("TICK", 2.0), _f("RHO", 0.7), _f("D_WAIT", 20.0), _f("D_ADM", 25.0)
CLIENT_TIMEOUT, MARGIN = _f("CLIENT_TIMEOUT", 30.0), _f("MARGIN", 1.0)
BETA, TAU, FAST = _f("BETA", 6.0), _f("TAU", 10.0), _f("FAST", 4.0)
S0, D0, DISCOVERY = _f("S0", 0.2), _f("D0", 10.0), _f("DISCOVERY", 1.0)
ADMISSION, EXPIRY, BACKLOG = _i("ADMISSION", 1), _i("EXPIRY", 1), _i("BACKLOG", 1)
HOLD, SCALE = _i("HOLD", 1), _i("SCALE", 1)

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
API = "https://kubernetes.default.svc"
SCALE_PATH = f"/apis/apps/v1/namespaces/{NS}/deployments/{DEP}/scale"
SLICES = (f"/apis/discovery.k8s.io/v1/namespaces/{NS}/endpointslices"
          f"?labelSelector=kubernetes.io%2Fservice-name%3D{SVC}")


def log(kind, *fields):
    print(",".join([f"{time.time():.3f}", kind] + [str(x) for x in fields]), flush=True)


class State:
    def __init__(self):
        self.q = deque()
        self.cv = asyncio.Condition()
        self.ready = {}              # "ip:port" -> pod name
        self.workers = {}
        self.busy = set()
        self.arrivals = deque()
        self.s_hat, self.d_hat, self.lam = S0, D0, 1.0
        self.idle, self.target = 0.0, N_MIN
        self.pending_up = deque()
        self.counts = dict(arrived=0, ok=0, rejected=0, expired=0, gone=0, upstream_err=0, retried=0)


def finish(item, status, body, ctype, tag):
    if not item["fut"].done():
        item["fut"].set_result((status, body, ctype, tag))


async def handle(request):
    st = request.app["st"]
    t_arr = time.monotonic()
    body = await request.read()
    st.arrivals.append(t_arr)
    st.counts["arrived"] += 1
    n = max(1, len(st.ready))
    if ADMISSION and len(st.q) * st.s_hat / n + st.s_hat > D_ADM:
        st.counts["rejected"] += 1
        log("drop", "rejected", len(st.q), n)
        return web.Response(status=503, text="rejected by admission control", headers={"X-Drain": "rejected"})
    item = dict(t=t_arr, body=body, ctype=request.headers.get("Content-Type", "application/octet-stream"),
                path=request.path_qs, req=request, fut=asyncio.get_running_loop().create_future())
    async with st.cv:
        st.q.append(item)
        st.cv.notify()
    status, data, ctype, tag = await item["fut"]
    return web.Response(status=status, body=data, headers={"Content-Type": ctype or "text/plain", "X-Drain": tag})


async def worker(app, backend):
    st, sess = app["st"], app["ctx"]["up"]
    while True:
        async with st.cv:
            while not st.q and backend in st.ready:
                await st.cv.wait()
            if backend not in st.ready:
                break
            item = st.q.popleft()
        if item["fut"].done():
            continue
        tr = item["req"].transport
        if tr is None or tr.is_closing():
            st.counts["gone"] += 1
            log("drop", "gone", round(time.monotonic() - item["t"], 2))
            finish(item, 503, b"client gone", "text/plain", "gone")
            continue
        if EXPIRY and time.monotonic() - item["t"] + st.s_hat > CLIENT_TIMEOUT - MARGIN:
            st.counts["expired"] += 1
            log("drop", "expired", round(time.monotonic() - item["t"], 2))
            finish(item, 503, b"expired before service", "text/plain", "expired")
            continue
        st.busy.add(backend)
        t1 = time.monotonic()
        try:
            async with sess.post(f"http://{backend}{item['path']}", data=item["body"],
                                 headers={"Content-Type": item["ctype"]}) as r:
                data = await r.read()
                status, ctype = r.status, r.headers.get("Content-Type", "application/json")
            if status == 200:
                st.s_hat = 0.9 * st.s_hat + 0.1 * (time.monotonic() - t1)
                st.counts["ok"] += 1
            else:
                st.counts["upstream_err"] += 1
            finish(item, status, data, ctype, "ok")
        except (ClientError, asyncio.TimeoutError, OSError) as e:
            if not item.get("retried"):
                item["retried"] = True
                st.counts["retried"] += 1
                async with st.cv:
                    st.q.appendleft(item)
                    st.cv.notify()
            else:
                st.counts["upstream_err"] += 1
                finish(item, 502, b"upstream error", "text/plain", "error")
            log("error", "upstream", backend, type(e).__name__)
            await asyncio.sleep(0.2)
        finally:
            st.busy.discard(backend)
    st.workers.pop(backend, None)


async def k8s(app, method, path, body=None, ctype="application/json"):
    with open(f"{SA}/token") as f:
        token = f.read().strip()
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = ctype
        data = json.dumps(body)
    async with app["ctx"]["k8s"].request(method, API + path, headers=headers, data=data) as r:
        txt = await r.text()
        if r.status >= 300:
            raise RuntimeError(f"{method} {path} -> HTTP {r.status}: {txt[:200]}")
        return json.loads(txt) if txt else {}


async def ready_backends(app):
    if STATIC:
        return {b: "static" for b in STATIC}
    data = await k8s(app, "GET", SLICES)
    out = {}
    for sl in data.get("items", []):
        for ep in sl.get("endpoints") or []:
            c = ep.get("conditions") or {}
            if c.get("ready") and not c.get("terminating"):
                for ip in ep.get("addresses") or []:
                    out[f"{ip}:{TARGET_PORT}"] = (ep.get("targetRef") or {}).get("name", "?")
    return out


async def discovery(app):
    st = app["st"]
    while True:
        try:
            cur = await ready_backends(app)
            new, gone = set(cur) - set(st.ready), set(st.ready) - set(cur)
            now = time.monotonic()
            for _ in new:
                if st.pending_up:
                    st.d_hat = 0.7 * st.d_hat + 0.3 * (now - st.pending_up.popleft())
            async with st.cv:
                st.ready = cur
                st.cv.notify_all()
            for b in new:
                if b not in st.workers:
                    st.workers[b] = asyncio.create_task(worker(app, b))
            if new or gone:
                log("pods", len(cur), "+" + "|".join(sorted(new)), "-" + "|".join(sorted(gone)), round(st.d_hat, 2))
        except Exception as e:
            log("error", "discovery", repr(e)[:150])
        await asyncio.sleep(DISCOVERY)


def count_since(st, t):
    n = 0
    for a in reversed(st.arrivals):
        if a < t:
            break
        n += 1
    return n


async def apply_scale(app, n, now):
    st = app["st"]
    old = st.target
    if SCALE and not STATIC:
        try:
            await k8s(app, "PATCH", SCALE_PATH, {"spec": {"replicas": n}}, "application/merge-patch+json")
        except Exception as e:
            log("error", "scale", repr(e)[:150])
            return
    st.target = n
    for _ in range(max(0, n - old)):
        st.pending_up.append(now)
    while len(st.pending_up) > max(0, n - len(st.ready)):
        st.pending_up.pop()
    log("scale", old, n)


async def controller(app):
    st = app["st"]
    if STATIC:
        st.target = max(N_MIN, len(STATIC))
    else:
        try:
            st.target = int((await k8s(app, "GET", SCALE_PATH)).get("spec", {}).get("replicas", N_MIN))
        except Exception as e:
            log("error", "get_scale", repr(e)[:150])
    while True:
        await asyncio.sleep(TICK)
        now = time.monotonic()
        while st.arrivals and st.arrivals[0] < now - 120:
            st.arrivals.popleft()
        a = 1.0 - math.exp(-TICK / TAU)
        st.lam = a * count_since(st, now - TICK) / TICK + (1 - a) * st.lam
        lam_up = max(st.lam, count_since(st, now - FAST) / FAST)
        mu, d = 1.0 / max(0.02, st.s_hat), st.d_hat
        n_ready, backlog = len(st.ready), len(st.q) + len(st.busy)
        if BACKLOG:
            bp = backlog + max(0.0, lam_up - n_ready * mu) * d
            n_up = math.ceil((lam_up + bp / max(2.0, D_WAIT - d)) / (RHO * mu))
        else:
            n_up = math.ceil(lam_up / (RHO * mu))
        decision = None
        if n_up > st.target:
            st.idle, decision = 0.0, n_up
        else:
            n_need = max(N_MIN, math.ceil(st.lam / (RHO * mu)))
            if n_need < st.target and not st.q:
                st.idle += TICK
                if st.idle >= (BETA * d if HOLD else 0.0):
                    st.idle, decision = 0.0, n_need
            else:
                st.idle = 0.0
        if decision is not None:
            decision = max(N_MIN, min(N_MAX, decision))
            if decision != st.target:
                await apply_scale(app, decision, now)
        log("tick", round(st.lam, 3), round(lam_up, 3), len(st.q), len(st.busy), n_ready, st.target,
            round(st.s_hat, 4), round(d, 2), round(st.idle, 1))


async def stats(request):
    st = request.app["st"]
    return web.json_response(dict(
        counts=st.counts, queue=len(st.q), busy=len(st.busy), ready=len(st.ready), target=st.target,
        s_hat=st.s_hat, d_hat=st.d_hat, lam=st.lam,
        config=dict(RHO=RHO, D_WAIT=D_WAIT, D_ADM=D_ADM, BETA=BETA, TAU=TAU, FAST=FAST, TICK=TICK,
                    ADMISSION=ADMISSION, EXPIRY=EXPIRY, BACKLOG=BACKLOG, HOLD=HOLD, N_MIN=N_MIN, N_MAX=N_MAX)))


async def healthz(request):
    return web.Response(text="ok")


async def on_startup(app):
    ctx = app["ctx"]
    ctx["up"] = ClientSession(timeout=ClientTimeout(total=60, connect=5),
                              connector=TCPConnector(limit=0, keepalive_timeout=4))
    if not STATIC:
        sslctx = ssl.create_default_context(cafile=f"{SA}/ca.crt")
        ctx["k8s"] = ClientSession(timeout=ClientTimeout(total=10), connector=TCPConnector(ssl=sslctx))
    ctx["tasks"] = [asyncio.create_task(discovery(app)), asyncio.create_task(controller(app))]
    log("start", NS, DEP, SVC, f"static={len(STATIC)}", f"rho={RHO}", f"d_wait={D_WAIT}", f"d_adm={D_ADM}",
        f"beta={BETA}", f"adm={ADMISSION}", f"exp={EXPIRY}", f"backlog={BACKLOG}", f"hold={HOLD}")


async def on_cleanup(app):
    for t in app["ctx"].get("tasks", []) + list(app["st"].workers.values()):
        t.cancel()
    for k in ("up", "k8s"):
        if app["ctx"].get(k) is not None:
            await app["ctx"][k].close()


def main():
    app = web.Application(client_max_size=20 * 1024 * 1024)
    app["st"] = State()
    app["ctx"] = {}
    app.router.add_post("/predict", handle)
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/drain/stats", stats)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    web.run_app(app, host="0.0.0.0", port=PORT, access_log=None)


if __name__ == "__main__":
    main()