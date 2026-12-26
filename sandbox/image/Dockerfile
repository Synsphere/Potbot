# Build-time only: Docker Compose makes an immutable Linux rootfs. Potbot NEVER
# uses Docker for sandbox execution. Downloads stay in the host-side /var/ai bind.
ARG BASE_IMAGE
FROM ${BASE_IMAGE} AS native-inference
ARG NATIVE_INFERENCE=0
RUN mkdir -p /opt/potbot/native-inference \
    && if [ "$NATIVE_INFERENCE" = 1 ]; then \
        apt-get update \
        && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
            ca-certificates build-essential python3-dev python3-venv \
        && python3 -m venv --copies /opt/potbot/native-inference \
        && CMAKE_BUILD_PARALLEL_LEVEL=2 \
            CMAKE_ARGS="-DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DGGML_RPC=OFF" \
            /opt/potbot/native-inference/bin/pip install --no-cache-dir "llama-cpp-python==0.3.19" \
        && chmod -R a-w /opt/potbot/native-inference; \
    else test "$NATIVE_INFERENCE" = 0; fi

FROM ${BASE_IMAGE}
COPY --from=native-inference /opt/potbot/native-inference /opt/potbot/native-inference
ARG SOURCE_COMMIT
LABEL org.opencontainers.image.title="Potbot minimal Linux sandbox rootfs" \
      org.opencontainers.image.source="https://github.com/kieransimkin/potbot" \
      org.opencontainers.image.revision="${SOURCE_COMMIT}"
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        bash ca-certificates coreutils findutils grep sed git gzip tar util-linux \
        python3 python3-venv chromium fonts-liberation xterm \
        figlet fortune-mod fortunes-min lolcat \
    && apt-get clean && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /home /var/ai /opt/potbot/models /usr/local/tools /usr/local/skills /etc/ai /etc/ai-past /etc/skel/.cache /etc/skel/.ollama \
    && mkdir -p /var/logs/ai \
    && touch /AGENTS.md /MODEL.md /MEMORY.md \
    && chmod 0444 /AGENTS.md /MODEL.md /MEMORY.md \
    && chmod 2775 /usr/local/tools /etc/ai \
    && ln -s /usr/local/tools /etc/skel/Tools \
    && ln -s /var/ai/cache/huggingface /etc/skel/.cache/huggingface \
    && ln -s /var/ai/cache/torch /etc/skel/.cache/torch \
    && ln -s /var/ai/cache/whisper /etc/skel/.cache/whisper \
    && ln -s /var/ai/cache/modelscope /etc/skel/.cache/modelscope \
    && ln -s /var/ai/cache/insightface /etc/skel/.cache/insightface \
    && ln -s /var/ai/cache/keras /etc/skel/.cache/keras \
    && ln -s /var/ai/cache/ultralytics /etc/skel/.cache/ultralytics \
    && ln -s /var/ai/cache/ollama/models /etc/skel/.ollama/models \
    && rm -rf /tmp /var/tmp \
    && ln -s /home/.tmp /tmp \
    && ln -s /home/.tmp /var/tmp
# These must stay in sync with potbot.tools.model_cache_routes.MODEL_ENV.
ENV HOME=/home PATH=/usr/bin:/bin LANG=C.UTF-8 TMPDIR=/home/.tmp \
    POTBOT_AI_HOME=/var/ai POTBOT_SHARED_MODELS=/opt/potbot/models \
    HF_HOME=/var/ai/cache/huggingface \
    HF_HUB_CACHE=/var/ai/cache/huggingface/hub \
    HF_XET_CACHE=/var/ai/cache/huggingface/xet \
    HUGGINGFACE_HUB_CACHE=/var/ai/cache/huggingface/hub \
    TORCH_HOME=/var/ai/cache/torch MODELSCOPE_CACHE=/var/ai/cache/modelscope/hub \
    OLLAMA_MODELS=/var/ai/cache/ollama/models XDG_CACHE_HOME=/var/ai/cache \
    SENTENCE_TRANSFORMERS_HOME=/var/ai/cache/sentence-transformers \
    TFHUB_CACHE_DIR=/var/ai/cache/tensorflow-hub KERAS_HOME=/var/ai/cache/keras \
    WHISPER_CACHE=/var/ai/cache/whisper INSIGHTFACE_HOME=/var/ai/cache/insightface
# Xpra-controlled browser is part of the separately qualified immutable image.
# A copied Python executable keeps the guest path inside the rootfs admission.
RUN python3 -m venv --copies /opt/potbot/browser \
    && /opt/potbot/browser/bin/pip install --no-cache-dir \
         playwright==1.64.1 patchright==1.64.2 playwright-stealth==2.0.3
COPY src/potbot/tools/xpra_browser_worker.py /opt/potbot/browser_worker.py
COPY src/potbot/tools/browser_https_routes.py /opt/potbot/browser_https_routes.py
# Standalone owner runtime: no agent recipe is enabled by this image content.
COPY src/potbot/tools/native_owner_browser_worker.py /opt/potbot/native_owner_browser_worker.py
COPY src/potbot/tools/native_owner_browser.py src/potbot/tools/connect_policy.py /opt/potbot/potbot/tools/
COPY src/potbot/domain/errors.py /opt/potbot/potbot/domain/
COPY sandbox/clients/context_client.py /opt/potbot/context_client.py
# Diagnostic worker: exercised only by explicit host qualification.
COPY sandbox/qualification/worker_probe.py /usr/local/libexec/potbot-worker-probe
COPY src/potbot/tools/queue_transport_worker.py /usr/local/libexec/potbot-queue-transport
COPY src/potbot/tools/python_profile_worker.py /usr/local/libexec/potbot-python-profile
COPY src/potbot/tools/native_model_worker.py /usr/local/libexec/potbot-local-model
RUN chmod 0555 /usr/local/libexec/potbot-worker-probe /usr/local/libexec/potbot-queue-transport \
    /usr/local/libexec/potbot-python-profile /usr/local/libexec/potbot-local-model
WORKDIR /home
CMD ["/bin/bash"]
