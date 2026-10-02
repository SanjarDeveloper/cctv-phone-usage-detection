cd /app/models
t(){ /usr/src/tensorrt/bin/trtexec --onnx=$1 --shapes=images:2x3x$2x$2 --fp16 > /tmp/t.log 2>&1; echo "$1 b2@$2: $(grep 'GPU Compute Time' /tmp/t.log | grep -oE 'median = [0-9.]+ ms')"; }
for s in 640 960 1280 1600; do t yolo26s.onnx $s; done
for s in 640 960 1280; do t yolo26s-pose.onnx $s; done
