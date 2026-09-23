#!/bin/bash
# Build the YOLO parser + TensorRT engines INSIDE the DeepStream image (needs the GPU).
# BATCH must equal the number of cameras.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; BATCH=${BATCH:-2}
docker run --rm --gpus all -v "$ROOT":/app -e BATCH=$BATCH phonewatch-ds:1 bash -c '
  set -e; cd /app/models
  make -C nvdsinfer_custom_impl_Yolo SMS=120 && cp nvdsinfer_custom_impl_Yolo/libnvdsinfer_custom_impl_Yolo.so .
  T=/usr/src/tensorrt/bin/trtexec
  $T --onnx=yolo11s.onnx --shapes=images:${BATCH}x3x1280x1280 --fp16 --saveEngine=yolo11s_1280_b${BATCH}_fp16.engine
  $T --onnx=yolo11s-pose.onnx --shapes=images:${BATCH}x3x640x640 --fp16 --saveEngine=yolo11s-pose_640_b${BATCH}_fp16.engine'
