# The training scripts (src/training/learn.py and src/training/evolve.py) in a
# container, with the Rust kernel built in and PyTorch for an NVIDIA card.
#
# Build it from the project folder (docker-bake.hcl has the details):
#
#   docker buildx bake train
#
# The image is the game's code and nothing to play it on: no heroes, maps,
# rulesets or settings are in it. It only has to be rebuilt when the Rust
# kernel, the senses helper or the Python packages change. Everything else
# reaches a running pod through buckets (src/scripts/training/control.py):
# the content from the content bucket, and each run's settings and builds,
# and the Python code if you want, from the runs bucket.
#
# Run it on a machine with an NVIDIA card and the NVIDIA container toolkit:
#
#   docker run --rm --gpus all --shm-size=4g -v /somewhere/runs:/runs \
#     -e SYNC_BUCKET=... -e CONTENT_BUCKET=... hero-train
#
# (Both buckets can be plain folders mounted into the container.)
#
# --shm-size matters: the workers hand senses to the networks through shared
# memory, and Docker's default allowance (64 MB) is too small for many workers.
#
# src/scripts/training/entrypoint.py lists everything that can be set with -e.
# server.Dockerfile is a different thing: the game server.

# ---- stage 1: compile the Rust kernel and the senses helper into Python packages
FROM python:3.12-slim AS kernel
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
ENV PATH="/root/.cargo/bin:${PATH}"
WORKDIR /build
COPY src/kernel-rs ./src/kernel-rs
COPY src/training/senses-rs ./src/training/senses-rs
RUN pip wheel --no-cache-dir --no-deps ./src/kernel-rs/python ./src/training/senses-rs -w /wheels
# a fingerprint of what was just compiled, so the pod can tell when fetched code needs a newer image
COPY src/scripts/training/kernel_hash.py /tmp/kernel_hash.py
RUN python /tmp/kernel_hash.py /build > /build/.kernel_hash

# ---- stage 2: what actually runs
FROM python:3.12-slim
# On Linux, the standard PyTorch package carries its own NVIDIA libraries; the
# machine only has to supply the driver. To pin a version: --build-arg TORCH=torch==2.9.0
ARG TORCH=torch
# PyTorch is several gigabytes: it gets a layer of its own, so changing the small packages below
# does not send it to the registry again.
RUN pip install --no-cache-dir ${TORCH}
RUN pip install --no-cache-dir "numpy>=1.24" "pyyaml>=6" "pydantic>=2" awscli boto3
# an SSH server (for RunPod, to watch a run and copy it off), rsync, and git to fetch code a run asks for
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-server rsync git \
    && rm -rf /var/lib/apt/lists/*
COPY --from=kernel /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels

# the same layout as the project folder, so paths in settings files hold
WORKDIR /game
COPY src/heroshooter ./src/heroshooter
COPY src/training ./src/training
COPY src/scripts/training ./src/scripts/training
COPY --from=kernel /build/.kernel_hash ./.kernel_hash
# which commit the image was built from, if the build was told (docker-bake.hcl passes it)
ARG COMMIT=""
RUN printf '%s\n' "${COMMIT}" > .image_commit

ENV PYTHONUNBUFFERED=1 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility \
    SCRIPT=src/training/learn.py \
    RUN_FOLDER=/runs/deep
VOLUME /runs
ENTRYPOINT ["python", "src/scripts/training/entrypoint.py"]
