#!/bin/bash
# Build the YOLO parser + TensorRT engines INSIDE the DeepStream image (needs the GPU).
# Engine file names must match models/config_*.txt. Batch 2 for the full-frame models (works for 1-2 cameras);
# the phone model runs on person crops, so it gets a dynamic batch of 1..16.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
docker run --rm --gpus all -v "$ROOT":/app phonewatch-ds:1 bash -c '
  set -e; cd /app/models
  make -C nvdsinfer_custom_impl_Yolo SMS=120 && cp nvdsinfer_custom_impl_Yolo/libnvdsinfer_custom_impl_Yolo.so .
  T=/usr/src/tensorrt/bin/trtexec
  $T --onnx=yolo26s.onnx --shapes=images:2x3x960x960 --fp16 --saveEngine=yolo26s_960_b2_fp16.engine
  $T --onnx=yolo26s.onnx --minShapes=images:1x3x640x640 --optShapes=images:8x3x640x640 \
     --maxShapes=images:16x3x640x640 --fp16 --saveEngine=yolo26s_640_b16_fp16.engine
  $T --onnx=yolo26s-pose.onnx --shapes=images:2x3x640x640 --fp16 --saveEngine=yolo26s-pose_640_b2_fp16.engine'
