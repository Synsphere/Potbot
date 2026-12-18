# Immutable libraries and worker scripts only. Checkpoints live in /var/ai.
ARG PYTHON_IMAGE
ARG SYSTEM_IMAGE
FROM ${PYTHON_IMAGE} AS python-runtime
FROM ${SYSTEM_IMAGE} AS media-build
COPY --from=python-runtime /usr/local /opt/potbot/media/runtime
COPY sandbox/image/requirements-media.txt /opt/potbot/media/requirements.txt
COPY sandbox/image/requirements-stemlab.txt /opt/potbot/stemlab/requirements.txt
RUN mkdir -p /home/.tmp && chmod 1777 /home/.tmp \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       tesseract-ocr libmagic1 libgl1 libglib2.0-0 libsndfile1 libgomp1 \
    && apt-get clean && rm -rf /var/lib/apt/lists/* \
    && printf '%s\n' /opt/potbot/media/runtime/lib > /etc/ld.so.conf.d/potbot-media.conf \
    && /usr/sbin/ldconfig \
    && /opt/potbot/media/runtime/bin/python3.13 -I -m venv --copies /opt/potbot/media/venv \
    && /opt/potbot/media/venv/bin/python -I -m pip install --no-cache-dir \
       --require-hashes --only-binary=:all: --index-url https://pypi.org/simple \
       --extra-index-url https://download.pytorch.org/whl/cpu \
       -r /opt/potbot/media/requirements.txt \
    && /opt/potbot/media/runtime/bin/python3.13 -I -m venv --copies /opt/potbot/stemlab/venv \
    && /opt/potbot/stemlab/venv/bin/python -I -m pip install --no-cache-dir \
       --require-hashes --only-binary=:all: --index-url https://pypi.org/simple \
       --extra-index-url https://download.pytorch.org/whl/cpu \
       -r /opt/potbot/stemlab/requirements.txt \
    && mkdir -p /var/ai/models/pixelcue/ocr /var/ai/models/stemlab/swift-f0 \
    && mv /usr/share/tesseract-ocr/5/tessdata/*.traineddata /var/ai/models/pixelcue/ocr/ \
    && mv /opt/potbot/stemlab/venv/lib/python3.13/site-packages/swift_f0/model.onnx /var/ai/models/stemlab/swift-f0/model.onnx \
    && ln -s /var/ai/models/stemlab/swift-f0/model.onnx /opt/potbot/stemlab/venv/lib/python3.13/site-packages/swift_f0/model.onnx
COPY src/potbot /opt/potbot/media/venv/lib/python3.13/site-packages/potbot
COPY src/potbot /opt/potbot/stemlab/venv/lib/python3.13/site-packages/potbot
COPY src/potbot/tools/pixelcue_worker.py /opt/potbot/media/pixelcue_worker.py
COPY src/potbot/tools/stemlab_worker.py /opt/potbot/media/stemlab_worker.py
COPY src/potbot/tools/rastermoves_worker.py /opt/potbot/media/rastermoves_worker.py
COPY sandbox/image/media-entrypoint.sh /opt/potbot/media/entrypoint.sh
RUN for tool in pixelcue stemlab rastermoves; do \
      runtime=media; if [ "$tool" = stemlab ]; then runtime=stemlab; fi; sed -e "s/@TOOL@/$tool/g" -e "s/@RUNTIME@/$runtime/g" /opt/potbot/media/entrypoint.sh > /usr/local/libexec/potbot-$tool; \
      chmod 0555 /usr/local/libexec/potbot-$tool; \
    done \
    && mkdir -p /var/ai/models/rastermoves \
    && chown -R 65534:65534 /var/ai/models \
    && chmod -R a+rX /var/ai/models \
    && chmod 1777 /var/ai
COPY sandbox/image/check_media_runtime.py /opt/potbot/media/check_runtime.py
RUN VIBEFLOW_MOVES=0 VIBEFLOW_AUTOSTART=0 \
    /usr/bin/setpriv --reuid=65534 --regid=65534 --clear-groups \
    /opt/potbot/media/venv/bin/python -I /opt/potbot/media/check_runtime.py \
    > /opt/potbot/media/build-smoke.json \
    && chmod -R a-w /opt/potbot/media/runtime /opt/potbot/media/venv /opt/potbot/stemlab/venv

FROM ${SYSTEM_IMAGE}
ARG SOURCE_COMMIT
LABEL org.opencontainers.image.title="Potbot StemLab PixelCue RasterMoves CPU workers" \
      org.opencontainers.image.source="https://github.com/Synsphere/Potbot" \
      org.opencontainers.image.revision="${SOURCE_COMMIT}"
RUN mkdir -p /home/.tmp && chmod 1777 /home/.tmp \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       tesseract-ocr libmagic1 libgl1 libglib2.0-0 libsndfile1 libgomp1 \
    && rm -f /usr/share/tesseract-ocr/5/tessdata/*.traineddata \
    && apt-get clean && rm -rf /var/lib/apt/lists/*
COPY --from=media-build /opt/potbot/media /opt/potbot/media
COPY --from=media-build /opt/potbot/stemlab /opt/potbot/stemlab
COPY --from=media-build /usr/local/libexec/potbot-pixelcue /usr/local/libexec/potbot-pixelcue
COPY --from=media-build /usr/local/libexec/potbot-stemlab /usr/local/libexec/potbot-stemlab
COPY --from=media-build /usr/local/libexec/potbot-rastermoves /usr/local/libexec/potbot-rastermoves
RUN printf '%s\n' /opt/potbot/media/runtime/lib > /etc/ld.so.conf.d/potbot-media.conf \
    && /usr/sbin/ldconfig
