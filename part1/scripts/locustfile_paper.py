import csv
import os
import random
import time

import gevent
from locust import HttpUser, task, constant, events

IMAGE_DIR = "coco128/coco128/images/train2017"
LABELS = "a person,a car,a dog,a cat,food on a plate,a building,a sports scene,an animal outdoors"

PATTERN = os.environ.get("PATTERN", "burst")
REQLOG = os.environ.get("REQLOG", "requests_log.csv")
HOST_HEADER = os.environ.get("KEDA_HOST_HEADER")
LAMBDA_BASE = float(os.environ.get("LAMBDA_BASE", "1"))
LAMBDA_BURST = float(os.environ.get("LAMBDA_BURST", "10"))
LAMBDA_STEADY = float(os.environ.get("LAMBDA_STEADY", "3.7"))
T1, T2, T3 = 180, 180, 240
DURATION = T1 + T2 + T3

IMAGES = {}
for fn in os.listdir(IMAGE_DIR):
    if fn.endswith(".jpg"):
        with open(os.path.join(IMAGE_DIR, fn), "rb") as f:
            IMAGES[fn] = f.read()
NAMES = list(IMAGES)

T0 = None
_file = None
_writer = None


def rate(t):
    if PATTERN == "steady":
        return LAMBDA_STEADY
    if t < T1:
        return LAMBDA_BASE
    if t < T1 + T2:
        return LAMBDA_BURST
    return LAMBDA_BASE


def phase(t):
    if PATTERN == "steady":
        return "steady"
    if t < T1:
        return "base1"
    if t < T1 + T2:
        return "burst"
    return "base2"


@events.test_start.add_listener
def on_start(environment, **kw):
    global _file, _writer
    _file = open(REQLOG, "w", newline="")
    _writer = csv.writer(_file)
    _writer.writerow(["send_epoch", "t_rel", "phase", "latency_ms", "status", "error"])


@events.request.add_listener
def on_request(request_type, name, response_time, response_length, response, context, exception, **kw):
    if _writer is None or T0 is None:
        return
    try:
        send = time.time() - response_time / 1000.0
        t = send - T0
        status = getattr(response, "status_code", 0) or 0
        err = "" if exception is None else type(exception).__name__
        _writer.writerow([f"{send:.3f}", f"{t:.2f}", phase(t), f"{response_time:.0f}", status, err])
    except ValueError:
        pass


@events.test_stop.add_listener
def on_stop(environment, **kw):
    if _file:
        _file.close()


class OpenLoopUser(HttpUser):
    wait_time = constant(1)

    def send(self):
        name = random.choice(NAMES)
        headers = {"Connection": "close"}
        if HOST_HEADER:
            headers["Host"] = HOST_HEADER
        self.client.post(
            "/predict",
            files={"file": (name, IMAGES[name], "image/jpeg")},
            data={"labels": LABELS},
            headers=headers,
            timeout=30,
        )

    @task
    def schedule(self):
        global T0
        T0 = time.time()
        while True:
            t = time.time() - T0
            if t >= DURATION:
                break
            gevent.sleep(random.expovariate(rate(t)))
            if time.time() - T0 >= DURATION:
                break
            gevent.spawn(self.send)
        gevent.sleep(3600)

