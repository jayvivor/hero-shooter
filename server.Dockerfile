# The game server in a container. Matches are played by the Rust kernel, so
# the first stage builds its Python module; the second is Python, that module
# and one package. Models and sounds are left out, because only views use them.
#
#   docker build -f server.Dockerfile -t hero-server .
FROM rust:1-slim AS kernel
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pip python3-venv \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /venv && /venv/bin/pip install --no-cache-dir "maturin>=1.7,<2"
WORKDIR /build
COPY src/kernel-rs ./kernel-rs
# abi3: one wheel for every Python from 3.10 on, whatever the builder's own is
RUN /venv/bin/maturin build --release --manifest-path kernel-rs/python/Cargo.toml --out /wheels

FROM python:3.12-slim
WORKDIR /game
COPY --from=kernel /wheels /wheels
RUN pip install --no-cache-dir "pyyaml>=6" /wheels/*.whl && rm -rf /wheels
# the same layout as the project folder: the code finds config/ and data/ beside src/
COPY src/heroshooter ./src/heroshooter
COPY config/packs ./config/packs
COPY config/builds ./config/builds
COPY serve.py ./
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/game/src
EXPOSE 47600
CMD ["python", "-m", "heroshooter", "serve", "--lobby", "--open"]
