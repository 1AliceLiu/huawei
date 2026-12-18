FROM nvcr.io/nvidia/deepstream@sha256:2e45070ad134b9ab2caa4a97ba4d52fa8744a4f0db30900bd92828d51425a69a

RUN apt-get update && apt-get install -y --no-install-recommends python3-gi python3-gst-1.0 \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m pip install --break-system-packages --no-cache-dir \
    torch==2.9.1 torchvision==0.24.1 --index-url https://download.pytorch.org/whl/cpu
RUN python3 -m pip install --break-system-packages --no-cache-dir \
    numpy==2.2.6 ultralytics==8.4.130 lap==0.5.13 av==19.0.1 \
    https://github.com/NVIDIA-AI-IOT/deepstream_python_apps/releases/download/v1.2.2/pyds-1.2.2-cp312-cp312-linux_x86_64.whl

WORKDIR /app
COPY deepstream_worker.py deepstream_adapter.py deepstream_weak.py realtime_web.py \
     region_calibration.py traffic_api.py traffic_count.py traffic_push.py record_traffic.py \
     stage_timing.py video_recorder.py pcu.py dahua_radar.py radar_image.py \
     radar_classifier.py radar_classifier_core.py /app/
COPY web/ /app/web/
COPY docker/yolo_parser.cpp docker/primary.txt /app/deploy/deepstream/
RUN g++ -std=c++17 -O2 -fPIC -shared /app/deploy/deepstream/yolo_parser.cpp \
    -I/opt/nvidia/deepstream/deepstream/sources/includes -I/usr/local/cuda/include \
    -o /app/deploy/deepstream/libyolo_parser.so \
    && python3 -c "from pathlib import Path; p=Path('/opt/nvidia/deepstream/deepstream/samples/configs/deepstream-app/config_tracker_NvDCF_perf.yml'); Path('/app/deploy/deepstream/tracker.yml').write_text(p.read_text().replace('checkClassMatch: 1', 'checkClassMatch: 0'))"

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 YOLO_CONFIG_DIR=/tmp \
    YOLO_AUTOINSTALL=false MPLCONFIGDIR=/tmp/matplotlib OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2
USER 10001:10001
CMD ["python3", "-u", "deepstream_worker.py"]
