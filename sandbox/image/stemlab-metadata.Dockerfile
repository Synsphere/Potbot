ARG PYTHON_IMAGE
ARG SYSTEM_IMAGE
FROM ${PYTHON_IMAGE} AS python-runtime
FROM ${SYSTEM_IMAGE}
ARG SOURCE_COMMIT
LABEL org.opencontainers.image.title="Potbot StemLab metadata CPU worker" \
      org.opencontainers.image.source="https://github.com/Synsphere/Potbot" \
      org.opencontainers.image.revision="${SOURCE_COMMIT}"
COPY --from=python-runtime /usr/local /opt/potbot/stemlab-metadata/runtime
COPY sandbox/image/requirements-stemlab-metadata.txt /opt/potbot/stemlab-metadata/requirements.txt
RUN printf '%s\n' /opt/potbot/stemlab-metadata/runtime/lib > /etc/ld.so.conf.d/potbot-stemlab-metadata.conf \
    && /usr/sbin/ldconfig \
    && /opt/potbot/stemlab-metadata/runtime/bin/python3.12 -I -m venv --copies /opt/potbot/stemlab-metadata/venv \
    && /opt/potbot/stemlab-metadata/venv/bin/python -I -m pip install --no-cache-dir \
        --no-deps --require-hashes --only-binary=:all: \
        --index-url https://pypi.org/simple -r /opt/potbot/stemlab-metadata/requirements.txt
COPY src/potbot/tools/stemlab_metadata_worker.py /opt/potbot/stemlab-metadata/worker.py
COPY sandbox/image/stemlab-metadata-entrypoint.sh /usr/local/libexec/potbot-stemlab-metadata
COPY sandbox/image/check_stemlab_metadata_runtime.py /opt/potbot/stemlab-metadata/check_runtime.py
RUN --network=none chmod 0555 /usr/local/libexec/potbot-stemlab-metadata \
    && chmod -R a-w /opt/potbot/stemlab-metadata \
    && mkdir -p /home/.tmp && chmod 1777 /home/.tmp \
    && /usr/bin/setpriv --reuid=65534 --regid=65534 --clear-groups \
       /opt/potbot/stemlab-metadata/venv/bin/python -IB /opt/potbot/stemlab-metadata/check_runtime.py \
       > /opt/potbot/stemlab-metadata/build-smoke.json \
    && chmod 0444 /opt/potbot/stemlab-metadata/build-smoke.json
