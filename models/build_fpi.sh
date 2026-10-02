cd /app/models
/usr/src/tensorrt/bin/trtexec --onnx=fpi_yolo26s_best.onnx --minShapes=images:1x3x640x640 --optShapes=images:8x3x640x640 \
  --maxShapes=images:16x3x640x640 --fp16 --saveEngine=fpi_yolo26s_640_b16_fp16.engine > /tmp/b.log 2>&1
grep "GPU Compute Time" /tmp/b.log | grep -oE "median = [0-9.]+ ms"; grep -oE "PASSED|FAILED" /tmp/b.log | tail -1
