import os
import random
from locust import HttpUser, task, between, LoadTestShape

IMAGE_DIR = "coco128/coco128/images/train2017"
IMAGE_FILES = [f for f in os.listdir(IMAGE_DIR) if f.endswith(".jpg")]
LABELS = "a person,a car,a dog,a cat,food on a plate,a building,a sports scene,an animal outdoors"
KEDA_HOST_HEADER = os.environ.get("KEDA_HOST_HEADER")


class ClipUser(HttpUser):
    wait_time = between(1, 2)

    @task
    def predict(self):
        image_name = random.choice(IMAGE_FILES)
        image_path = os.path.join(IMAGE_DIR, image_name)
        headers = {"Connection": "close"}
        if KEDA_HOST_HEADER:
            headers["Host"] = KEDA_HOST_HEADER
        with open(image_path, "rb") as f:
            self.client.post(
                "/predict",
                files={"file": (image_name, f, "image/jpeg")},
                data={"labels": LABELS},
                headers=headers,
            )


class BurstShape(LoadTestShape):
    # (end time in s, users, spawn rate)
    stages = [(120, 3, 3), (420, 60, 10), (600, 3, 10)]

    def tick(self):
        t = self.get_run_time()
        for end, users, rate in self.stages:
            if t < end:
                return (users, rate)
        return None
