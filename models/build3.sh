cd /app/models; T=/usr/src/tensorrt/bin/trtexec
$T --onnx=yolo26s.onnx --shapes=images:2x3x1600x1600 --fp16 --saveEngine=yolo26s_1600_b2_fp16.engine > /tmp/a.log 2>&1; echo "det1600 $(grep 'GPU Compute Time' /tmp/a.log | grep -oE 'median = [0-9.]+ ms') $(grep -oE 'PASSED|FAILED' /tmp/a.log | tail -1)"
$T --onnx=yolo26s-pose.onnx --shapes=images:2x3x960x960 --fp16 --saveEngine=yolo26s-pose_960_b2_fp16.engine > /tmp/b.log 2>&1; echo "pose960 $(grep 'GPU Compute Time' /tmp/b.log | grep -oE 'median = [0-9.]+ ms') $(grep -oE 'PASSED|FAILED' /tmp/b.log | tail -1)"
