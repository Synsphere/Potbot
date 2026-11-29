# Build-only derivative of an admitted Potbot system image. Model weights stay
# in the owning PixelCue project's models/ directory, outside OCI/release assets.
ARG PYTHON_IMAGE
ARG SYSTEM_IMAGE
FROM ${PYTHON_IMAGE} AS python-runtime

FROM ${SYSTEM_IMAGE}
ARG SOURCE_COMMIT
LABEL org.opencontainers.image.title="Potbot PixelCue CPU analysis worker" \
      org.opencontainers.image.source="https://github.com/Synsphere/Potbot" \
      org.opencontainers.image.revision="${SOURCE_COMMIT}"
COPY --from=python-runtime /usr/local /opt/potbot/pixelcue/runtime
COPY sandbox/image/requirements-pixelcue.txt /opt/potbot/pixelcue/requirements.txt
RUN mkdir -p /home/.tmp \
    && chmod 1777 /home/.tmp \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-eng libmagic1 libgl1 libglib2.0-0 \
    && apt-get clean && rm -rf /var/lib/apt/lists/* \
    && printf '%s\n' /opt/potbot/pixelcue/runtime/lib > /etc/ld.so.conf.d/potbot-pixelcue.conf \
    && ldconfig \
    && /opt/potbot/pixelcue/runtime/bin/python3.13 -I -m venv --copies /opt/potbot/pixelcue/venv \
    && /opt/potbot/pixelcue/venv/bin/python -I -m pip install --no-cache-dir \
        --require-hashes --only-binary=:all: \
        --index-url https://pypi.org/simple --extra-index-url https://download.pytorch.org/whl/cpu \
        -r /opt/potbot/pixelcue/requirements.txt \
    && mkdir -p /models \
    && ln -s /opt/potbot/models /models/pixelcue
COPY src/potbot/tools/pixelcue_worker.py /usr/local/libexec/potbot-pixelcue
RUN sed -i '1c\#!/opt/potbot/pixelcue/venv/bin/python -I' /usr/local/libexec/potbot-pixelcue \
    && chmod 0555 /usr/local/libexec/potbot-pixelcue
COPY sandbox/image/check_pixelcue_runtime.py /opt/potbot/pixelcue/check_runtime.py
# Build smoke only. Native Syn grants, rootfs admission and audited execution
# remain separate deployment gates on the actual Linux/WSL host.
RUN /opt/potbot/pixelcue/venv/bin/python -I /opt/potbot/pixelcue/check_runtime.py \
    && chmod -R a-w /opt/potbot/pixelcue
