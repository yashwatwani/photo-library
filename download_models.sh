#!/bin/sh
# Download the free, local AI models (about 620 MB in all). Run once after installing.
set -e
cd "$(dirname "$0")"
mkdir -p models
get() { [ -f "models/$1" ] || curl -fL -o "models/$1" "$2"; }
get yunet.onnx https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx
get sface.onnx https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx
get face_landmarker.task https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task
.venv/bin/python -c "from huggingface_hub import snapshot_download as s; s('laion/CLIP-ViT-B-32-laion2B-s34B-b79K', allow_patterns=['*.json','*.txt','model.safetensors'])"
echo "models ready"
