import os
import random
from locust import HttpUser, task, between
from locust import LoadTestShape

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
        headers = {}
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
    stages = [
        {"duration": 60, "users": 3, "spawn_rate": 1},
        {"duration": 90, "users": 15, "spawn_rate": 5},
        {"duration": 120, "users": 3, "spawn_rate": 3},
        {"duration": 150, "users": 15, "spawn_rate": 5},
        {"duration": 180, "users": 3, "spawn_rate": 3},
    ]

    def tick(self):
        run_time = self.get_run_time()
        elapsed = 0
        for stage in self.stages:
            elapsed += stage["duration"]
            if run_time < elapsed:
                return (stage["users"], stage["spawn_rate"])
        return None