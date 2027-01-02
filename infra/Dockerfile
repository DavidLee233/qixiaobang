FROM python:3.12-slim
ARG QXB_SOURCE_SHA256=unconfigured
ARG QXB_BUILD=7
LABEL org.opencontainers.image.version="0.3.0" io.qixiaobang.build=$QXB_BUILD io.qixiaobang.source-sha256=$QXB_SOURCE_SHA256
WORKDIR /srv
COPY services/backend/requirements*.txt ./
COPY services/backend/requirements_ocr.py ./
# 只下载已锁定的上游 wheel；安装时完整解析依赖，避免同名 cv2 文件被覆盖。
RUN pip download --no-cache-dir --only-binary=:all: --no-deps -r requirements-ocr.txt -d /tmp/ocr \
    && python -I -B requirements_ocr.py /tmp/ocr \
    && pip install --no-cache-dir --only-binary=:all: -r requirements.txt /tmp/ocr/*+qxb.1-*.whl \
    && pip check \
    && rm -f /tmp/ocr/*.whl \
    && useradd --uid 10001 --create-home qxb && mkdir -p /data/files && chown -R qxb /data
COPY services/backend/ .
USER qxb
