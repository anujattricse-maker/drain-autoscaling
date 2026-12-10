from onnxruntime.quantization import quantize_dynamic, QuantType

quantize_dynamic(
    model_input="clip-onnx/model.onnx",
    model_output="clip-onnx/model_int8.onnx",
    weight_type=QuantType.QUInt8,
)

print("Done. Check the file size difference below.")