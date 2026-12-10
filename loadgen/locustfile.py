"""
loadgen/locustfile.py: seeded open-loop Poisson load for Part II.
Same arrival process as Part I (locustfile_paper.py), but arrival times and images come from SEED, so
every variant receives exactly the same request sequence. Arrivals use thinning (exact non-homogeneous Poisson).
Env: PATTERN=burst|steady, SEED, REQLOG, DURATION (600), LAMBDA_BASE (1), LAMBDA_BURST (10), LAMBDA_STEADY (3.7)
"""
import csv
import os
import random
import time

import gevent
from locust import HttpUser, constant, events, task

IMAGE_DIR = os.path.join("coco128", "coco128", "images", "train2017")
LABELS = "a person,a car,a dog,a cat,food on a plate,a building,a sports scene,an animal outdoors"
PATTERN = os.environ.get("PATTERN", "burst")
SEED = int(os.environ.get("SEED", "1"))
REQLOG = os.environ.get("REQLOG", "requests_log.csv")
DURATION = float(os.environ.get("DURATION", "600"))
L_BASE = float(os.environ.get("LAMBDA_BASE", "1"))
L_BURST = float(os.environ.get("LAMBDA_BURST", "10"))
L_STEADY = float(os.environ.get("LAMBDA_STEADY", "3.7"))
T1, T2 = 0.3 * DURATION, 0.3 * DURATION

NAMES = sorted(f for f in os.listdir(IMAGE_DIR) if f.endswith(".jpg"))
IMAGES = {n: open(os.path.join(IMAGE_DIR, n), "rb").read() for n in NAMES}


def rate(t):
    if PATTERN == "steady":
        return L_STEADY
    return L_BURST if T1 <= t < T1 + T2 else L_BASE


def phase(t):
    if PATTERN == "steady":
        return "steady"
    return "base1" if t < T1 else ("burst" if t < T1 + T2 else "base2")


def make_plan():
    rng, lmax, t, plan = random.Random(SEED), max(L_BASE, L_BURST, L_STEADY), 0.0, []
    while True:
        t += rng.expovariate(lmax)
        if t >= DURATION:
            return plan
        if rng.random() < rate(t) / lmax:
            plan.append((t, rng.choice(NAMES)))


PLAN = make_plan()
T0, _file, _writer = None, None, None


@events.test_start.add_listener
def _start(environment, **kw):
    global _file, _writer
    _file = open(REQLOG, "w", newline="")
    _writer = csv.writer(_file)
    _writer.writerow(["send_epoch", "t_rel", "phase", "latency_ms", "status", "error", "x_drain"])


@events.request.add_listener
def _request(request_type, name, response_time, response_length, response, context, exception, **kw):
    if _writer is None or T0 is None:
        return
    send = time.time() - response_time / 1000.0
    t = send - T0
    status = getattr(response, "status_code", 0) or 0
    err = "" if exception is None else type(exception).__name__
    xd = ""
    try:
        if response is not None and response.headers is not None:
            xd = response.headers.get("X-Drain", "")
    except Exception:
        pass
    _writer.writerow([f"{send:.3f}", f"{t:.2f}", phase(t), f"{response_time:.0f}", status, err, xd])


@events.test_stop.add_listener
def _stop(environment, **kw):
    if _file:
        _file.close()


class OpenLoopUser(HttpUser):
    wait_time = constant(1)

    def send(self, name):
        self.client.post("/predict", files={"file": (name, IMAGES[name], "image/jpeg")},
                         data={"labels": LABELS}, headers={"Connection": "close"}, timeout=30)

    @task
    def schedule(self):
        global T0
        T0 = time.time()
        for t, name in PLAN:
            delay = T0 + t - time.time()
            if delay > 0:
                gevent.sleep(delay)
            gevent.spawn(self.send, name)
        gevent.sleep(3600)