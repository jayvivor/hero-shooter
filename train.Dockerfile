# The training scripts (training/learn.py and training/evolve.py) in a
# container, with the Rust kernel built in and PyTorch for an NVIDIA card.
#
# Build it from the project folder, not from this one:
#
#   docker build -f cloud/Dockerfile -t hero-train .
#
# Run it on a machine with an NVIDIA card and the NVIDIA container toolkit:
#
#   docker run --rm --gpus all --shm-size=4g -v /somewhere/runs:/runs \
#     -e SETTINGS=training/config/learn.yaml hero-train
#
# --shm-size matters: the workers hand senses to the networks through shared
# memory, and Docker's default allowance (64 MB) is too small for many workers.
#
# The root Dockerfile is a different thing: the game server.

# ---- stage 1: compile the Rust kernel into a Python package
FROM python:3.12-slim AS kernel
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
ENV PATH="/root/.cargo/bin:${PATH}"
WORKDIR /src
COPY kernel-rs ./kernel-rs
RUN pip wheel --no-cache-dir --no-deps ./kernel-rs/python -w /wheels

# ---- stage 2: what actually runs
FROM python:3.12-slim
# On Linux, the standard PyTorch package carries its own NVIDIA libraries; the
# machine only has to supply the driver. To pin a version: --build-arg TORCH=torch==2.9.0
ARG TORCH=torch
RUN pip install --no-cache-dir ${TORCH} "numpy>=1.24" "pyyaml>=6" "pydantic>=2"
COPY --from=kernel /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels

WORKDIR /game
COPY heroshooter ./heroshooter
COPY packs ./packs
COPY builds ./builds
COPY training ./training
COPY cloud/entrypoint.py ./cloud/entrypoint.py

ENV PYTHONUNBUFFERED=1 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility \
    SCRIPT=training/learn.py \
    SETTINGS=training/config/learn.yaml \
    RUN_FOLDER=/runs/deep
VOLUME /runs
ENTRYPOINT ["python", "src/scripts/training/entrypoint.py"]
