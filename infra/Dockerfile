FROM python:3.13-slim
ARG QXB_SOURCE_SHA256=unconfigured
LABEL org.opencontainers.image.version="0.3.0" io.qixiaobang.build="7" io.qixiaobang.source-sha256=$QXB_SOURCE_SHA256
WORKDIR /srv
COPY services/backend/requirements*.txt ./
# OCR使用headless OpenCV；核心依赖已逐项锁定，另装模型wheel避免GUI cv2冲突。
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --no-deps -r requirements-ocr.txt \
    && useradd --uid 10001 --create-home qxb && mkdir -p /data/files && chown -R qxb /data
COPY services/backend/ .
USER qxb
