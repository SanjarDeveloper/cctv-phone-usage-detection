FROM nvcr.io/nvidia/deepstream:9.1-triton-multiarch
ENV DEBIAN_FRONTEND=noninteractive PIP_BREAK_SYSTEM_PACKAGES=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends python3-gi python3-gst-1.0 gir1.2-gst-rtsp-server-1.0 \
    && rm -rf /var/lib/apt/lists/*
RUN pip3 install --no-cache-dir --ignore-installed \
    https://github.com/NVIDIA-AI-IOT/deepstream_python_apps/releases/download/v1.2.2/pyds-1.2.2-cp312-cp312-linux_x86_64.whl \
    numpy opencv-python-headless fastapi "uvicorn[standard]" httpx pyyaml
