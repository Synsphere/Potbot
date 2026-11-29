# Build-time checks may use OCR weights; published layers never include them.
# Runtime models come from the owning PixelCue project's read-only models/ mount.
ARG PYTHON_IMAGE
ARG SYSTEM_IMAGE
FROM ${PYTHON_IMAGE} AS python-runtime

FROM ${SYSTEM_IMAGE} AS pixelcue-build
COPY --from=python-runtime /usr/local /opt/potbot/pixelcue/runtime
COPY sandbox/image/requirements-pixelcue.txt /opt/potbot/pixelcue/requirements.txt
RUN mkdir -p /home/.tmp \
    && chmod 1777 /home/.tmp \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        tesseract-ocr libmagic1 libgl1 libglib2.0-0 \
    && apt-get clean && rm -rf /var/lib/apt/lists/* \
    && printf '%s\n' /opt/potbot/pixelcue/runtime/lib > /etc/ld.so.conf.d/potbot-pixelcue.conf \
    && /usr/sbin/ldconfig \
    && /opt/potbot/pixelcue/runtime/bin/python3.13 -I -m venv --copies /opt/potbot/pixelcue/venv \
    && /opt/potbot/pixelcue/venv/bin/python -I -m pip install --no-cache-dir \
        --require-hashes --only-binary=:all: \
        --index-url https://pypi.org/simple --extra-index-url https://download.pytorch.org/whl/cpu \
        -r /opt/potbot/pixelcue/requirements.txt \
    && mkdir -p /models /opt/potbot/pixelcue/models/ocr \
    && mv /usr/share/tesseract-ocr/5/tessdata/*.traineddata /opt/potbot/pixelcue/models/ocr/ \
    && ln -s /opt/potbot/pixelcue/models /models/pixelcue
COPY src/potbot/tools/pixelcue_worker.py /opt/potbot/pixelcue/worker.py
COPY sandbox/image/pixelcue-entrypoint.sh /usr/local/libexec/potbot-pixelcue
COPY sandbox/image/check_pixelcue_runtime.py /opt/potbot/pixelcue/check_runtime.py
RUN chmod 0555 /usr/local/libexec/potbot-pixelcue \
    && /usr/bin/setpriv --reuid=65534 --regid=65534 --clear-groups \
        /opt/potbot/pixelcue/venv/bin/python -I /opt/potbot/pixelcue/check_runtime.py \
        > /opt/potbot/pixelcue/build-smoke.json \
    && chmod -R a-w /opt/potbot/pixelcue/runtime /opt/potbot/pixelcue/venv

# Start again from the signed base: build-stage model layers are not ancestors
# of the published image. Remove package-provided trained data in this same RUN.
FROM ${SYSTEM_IMAGE}
ARG SOURCE_COMMIT
LABEL org.opencontainers.image.title="Potbot PixelCue CPU analysis worker" \
      org.opencontainers.image.source="https://github.com/Synsphere/Potbot" \
      org.opencontainers.image.revision="${SOURCE_COMMIT}"
RUN mkdir -p /home/.tmp /opt/potbot/pixelcue/models/ocr /models \
    && chmod 1777 /home/.tmp \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        tesseract-ocr libmagic1 libgl1 libglib2.0-0 \
    && mv /usr/share/tesseract-ocr/5/tessdata/*.traineddata /opt/potbot/pixelcue/models/ocr/ \
    && rm -rf /opt/potbot/pixelcue/models \
    && apt-get clean && rm -rf /var/lib/apt/lists/* \
    && ln -s /opt/potbot/models /models/pixelcue
COPY --from=pixelcue-build /opt/potbot/pixelcue/runtime /opt/potbot/pixelcue/runtime
COPY --from=pixelcue-build /opt/potbot/pixelcue/venv /opt/potbot/pixelcue/venv
COPY --from=pixelcue-build /opt/potbot/pixelcue/build-smoke.json /opt/potbot/pixelcue/build-smoke.json
COPY --from=pixelcue-build /opt/potbot/pixelcue/requirements.txt /opt/potbot/pixelcue/requirements.txt
COPY src/potbot/tools/pixelcue_worker.py /opt/potbot/pixelcue/worker.py
COPY sandbox/image/pixelcue-entrypoint.sh /usr/local/libexec/potbot-pixelcue
RUN printf '%s\n' /opt/potbot/pixelcue/runtime/lib > /etc/ld.so.conf.d/potbot-pixelcue.conf \
    && /usr/sbin/ldconfig \
    && chmod 0555 /usr/local/libexec/potbot-pixelcue \
    && chmod -R a-w /opt/potbot/pixelcue \
    && test -z "$(find /usr/share/tesseract-ocr -name '*.traineddata' -print)" \
    && /opt/potbot/pixelcue/venv/bin/python -I -c \
        "import torch,pixelcue; assert torch.__version__ == '2.14.1+cpu'; assert torch.version.cuda is None; assert pixelcue.__version__ == '0.9.4'"
