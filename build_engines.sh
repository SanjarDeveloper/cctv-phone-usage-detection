cd /app/models
T=/usr/src/tensorrt/bin/trtexec
[ -f yolo11s_1280_b2_fp16.engine ] || $T --onnx=yolo11s.onnx --shapes=images:2x3x1280x1280 --fp16 --saveEngine=yolo11s_1280_b2_fp16.engine 2>&1 | grep -E "GPU Compute Time|PASSED|FAILED"
[ -f yolo11s-pose_640_b2_fp16.engine ] || $T --onnx=yolo11s-pose.onnx --shapes=images:2x3x640x640 --fp16 --saveEngine=yolo11s-pose_640_b2_fp16.engine 2>&1 | grep -E "GPU Compute Time|PASSED|FAILED"
ls -la *.engine
