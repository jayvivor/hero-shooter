# The kernel (game server) in a container. It needs Python and one package;
# models and sounds are left out, because only views use them.
#
#   docker build -f server.Dockerfile -t hero-server .
FROM python:3.12-slim
WORKDIR /game
RUN pip install --no-cache-dir "pyyaml>=6"
# the same layout as the project folder: the code finds config/ and data/ beside src/
COPY src/heroshooter ./src/heroshooter
COPY config/packs ./config/packs
COPY config/builds ./config/builds
COPY serve.py ./
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/game/src
EXPOSE 47600
CMD ["python", "-m", "heroshooter", "serve", "--lobby", "--open"]
