#!/bin/bash
# Export Ultralytics weights to ONNX (dynamic batch). Run anywhere with `pip install ultralytics onnx onnxslim`.
# YOLO26 with dynamic=True exports the classic [84|56, anchors] layout, so NVIDIA's NvDsInferParseYoloV11 works as-is.
set -e
cd "$(dirname "$0")/../models"
for m in yolo26s yolo26s-pose; do
  yolo export model=$m.pt format=onnx dynamic=True imgsz=640 simplify=True opset=17
done
# YOLO parser from NVIDIA/DeepStream tools/yolo_deepstream
B=https://raw.githubusercontent.com/NVIDIA/DeepStream/HEAD/tools/yolo_deepstream/deepstream_yolo
mkdir -p nvdsinfer_custom_impl_Yolo
for f in labels.txt nvdsinfer_custom_impl_Yolo/Makefile nvdsinfer_custom_impl_Yolo/nvdsparsebbox_Yolo.cpp \
         nvdsinfer_custom_impl_Yolo/nvdsparsebbox_Yolo_cuda.cu; do curl -sfL $B/$f -o $f; done
