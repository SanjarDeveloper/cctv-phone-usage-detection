cd /app/models; T=/usr/src/tensorrt/bin/trtexec
$T --onnx=yolo26s.onnx --shapes=images:2x3x960x960 --fp16 --saveEngine=yolo26s_960_b2_fp16.engine 2>&1 | grep -E "median|PASSED|FAILED" | sed 's/.*GPU Compute Time/det960 b2 GPU/'
$T --onnx=yolo26s.onnx --minShapes=images:1x3x640x640 --optShapes=images:8x3x640x640 --maxShapes=images:16x3x640x640 --fp16 --saveEngine=yolo26s_640_b16_fp16.engine 2>&1 | grep -E "median|PASSED|FAILED" | sed 's/.*GPU Compute Time/phone640 b8 GPU/'
$T --loadEngine=yolo26s_640_b16_fp16.engine --shapes=images:4x3x640x640 2>&1 | grep -E "GPU Compute Time" | sed 's/.*GPU Compute Time/phone640 b4 GPU/'
$T --onnx=yolo26s-pose.onnx --shapes=images:2x3x640x640 --fp16 --saveEngine=yolo26s-pose_640_b2_fp16.engine 2>&1 | grep -E "median|PASSED|FAILED" | sed 's/.*GPU Compute Time/pose640 b2 GPU/'
