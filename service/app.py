from fastapi import FastAPI, File, UploadFile, Form
import onnxruntime as ort
from transformers import CLIPProcessor
from PIL import Image
import numpy as np
import io

app = FastAPI()

# Load these once when the server starts, not on every request.
# This matters a lot for latency: loading the model per-request would be extremely slow.
processor = CLIPProcessor.from_pretrained("clip-onnx")
session = ort.InferenceSession("clip-onnx/model_int8.onnx")
output_names = [o.name for o in session.get_outputs()]

@app.get("/health")
def health():
    return {"status": "ok"}

@app.post("/predict")
async def predict(file: UploadFile = File(...), labels: str = Form(...)):
    label_list = [l.strip() for l in labels.split(",")]

    image_bytes = await file.read()
    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")

    inputs = processor(text=label_list, images=image, return_tensors="np", padding=True)

    outputs = session.run(
        None,
        {
            "input_ids": inputs["input_ids"],
            "attention_mask": inputs["attention_mask"],
            "pixel_values": inputs["pixel_values"],
        },
    )

    logits_per_image = outputs[output_names.index("logits_per_image")]
    probs = np.exp(logits_per_image) / np.exp(logits_per_image).sum()

    results = [{"label": l, "score": float(p)} for l, p in zip(label_list, probs[0])]
    results.sort(key=lambda r: r["score"], reverse=True)

    return {"results": results}