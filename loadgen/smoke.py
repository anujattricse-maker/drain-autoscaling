"""Send N concurrent requests and print status, latency and X-Drain. Usage: python loadgen/smoke.py URL [N]"""
import concurrent.futures as cf
import glob
import os
import sys
import time

import requests

url = sys.argv[1].rstrip("/") + "/predict"
n = int(sys.argv[2]) if len(sys.argv) > 2 else 8
img = sorted(glob.glob(os.path.join("coco128", "coco128", "images", "train2017", "*.jpg")))[0]
data = open(img, "rb").read()
LABELS = "a person,a car,a dog,a cat,food on a plate,a building,a sports scene,an animal outdoors"


def one(i):
    t = time.time()
    try:
        r = requests.post(url, files={"file": ("x.jpg", data, "image/jpeg")}, data={"labels": LABELS}, timeout=60)
        return i, r.status_code, time.time() - t, r.headers.get("X-Drain", "-"), r.text[:60].replace("\n", " ")
    except Exception as e:
        return i, "ERR", time.time() - t, "-", repr(e)[:60]


with cf.ThreadPoolExecutor(n) as ex:
    for i, s, dt, x, txt in ex.map(one, range(n)):
        print(f"{i:2d} status={s} latency={dt:5.2f}s x-drain={x} {txt}")