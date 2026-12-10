import onnxruntime as ort
from transformers import CLIPProcessor
from PIL import Image, ImageDraw
import numpy as np

img = Image.new("RGB", (224, 224), "white")
draw = ImageDraw.Draw(img)
draw.rectangle([50, 50, 174, 174], fill="red")
img.save("test_image.png")

processor = CLIPProcessor.from_pretrained("clip-onnx")

labels = ["a red square", "a blue circle", "a photo of a dog", "a green triangle"]

inputs = processor(text=labels, images=img, return_tensors="np", padding=True)

# Only line that changed: point at the quantized model
session = ort.InferenceSession("clip-onnx/model_int8.onnx")

outputs = session.run(
    None,
    {
        "input_ids": inputs["input_ids"],
        "attention_mask": inputs["attention_mask"],
        "pixel_values": inputs["pixel_values"],
    },
)

output_names = [o.name for o in session.get_outputs()]
logits_per_image = outputs[output_names.index("logits_per_image")]

probs = np.exp(logits_per_image) / np.exp(logits_per_image).sum()
print("\nResults (INT8):")
for label, prob in zip(labels, probs[0]):
    print(f"  {label:25s} {prob*100:.2f}%")