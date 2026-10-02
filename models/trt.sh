cd /app/models
for n in yolo26s yolo26m; do for b in 4 8; do
  /usr/src/tensorrt/bin/trtexec --onnx=$n.onnx --shapes=images:${b}x3x640x640 --fp16 > /tmp/t.log 2>&1
  echo "$n b$b $(grep 'GPU Compute Time' /tmp/t.log | grep -oE 'median = [0-9.]+ ms')"
done; done
