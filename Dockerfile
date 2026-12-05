# The kernel (game server) in a container. It needs Python and one package;
# models and sounds are left out, because only views use them.
FROM python:3.12-slim
WORKDIR /game
RUN pip install --no-cache-dir "pyyaml>=6"
COPY heroshooter ./heroshooter
COPY packs ./packs
COPY builds ./builds
COPY serve.py ./
ENV PYTHONUNBUFFERED=1
EXPOSE 47600
CMD ["python", "-m", "heroshooter", "serve", "--lobby", "--open"]
