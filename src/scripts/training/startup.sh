#!/bin/bash
# For a Google Cloud machine (not used by infra/terraform, which is for RunPod).
# Runs as root every time the machine starts. It gets the code and the game
# content, brings back the run from the bucket, builds the container and
# trains, copying the run to the bucket as it goes.
set -uo pipefail
exec >> /var/log/hero.log 2>&1
echo "==== machine started $(date -u)"

attribute() {
  curl -sf -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/instance/attributes/$1"
}
BUCKET=$(attribute hero-bucket)
REPO=$(attribute hero-repo)
REF=$(attribute hero-ref)
SCRIPT=$(attribute hero-script)
SETTINGS=$(attribute hero-settings)
RUN_NAME=$(attribute hero-run-name)
SYNC_MINUTES=$(attribute hero-sync-minutes)
STOP_WHEN_DONE=$(attribute hero-stop-when-done)
WORK=/opt/hero
RUN="$WORK/runs/$RUN_NAME"
mkdir -p "$RUN"

save() {
  # the file a save is being written to is skipped; it is renamed once complete
  gcloud storage rsync --recursive --exclude='.*\.saving\..*' "$RUN" "gs://$BUCKET/runs/$RUN_NAME"
  gcloud storage cp /var/log/hero.log "gs://$BUCKET/logs/$RUN_NAME.log"
}

finish() {
  echo "==== $1 $(date -u)"
  save
  if [ "$STOP_WHEN_DONE" = "true" ]; then
    echo "shutting down"
    shutdown -h now
  fi
  exit 0
}

# ---- the graphics card's driver is installed on first start; wait for it
for attempt in $(seq 1 90); do
  nvidia-smi > /dev/null 2>&1 && break
  sleep 10
done
nvidia-smi || finish "failed: the NVIDIA driver did not come up"

# ---- Docker, able to hand the card to a container (already there on Google's images)
if ! command -v docker > /dev/null; then
  apt-get update && apt-get install -y docker.io
fi
if ! docker info 2> /dev/null | grep -qi nvidia; then
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit.gpg
  curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit.gpg] https://#' \
    > /etc/apt/sources.list.d/nvidia-container-toolkit.list
  apt-get update && apt-get install -y nvidia-container-toolkit
  nvidia-ctk runtime configure --runtime=docker
  systemctl restart docker
fi

# ---- the code from git, then the files git leaves out laid over it
rm -rf "$WORK/repo"
git clone --depth 1 --branch "$REF" "$REPO" "$WORK/repo" || finish "failed: could not clone $REPO ($REF)"
gcloud storage rsync --recursive "gs://$BUCKET/content" "$WORK/repo" || finish "failed: could not fetch the game content"

# ---- the run so far, if there is one
gcloud storage rsync --recursive "gs://$BUCKET/runs/$RUN_NAME" "$RUN" || echo "no earlier run in the bucket; starting fresh"

docker build -f "$WORK/repo/train.Dockerfile" -t hero-train "$WORK/repo" || finish "failed: the container did not build"

# ---- copy the run to the bucket every few minutes while training
(
  while true; do
    sleep $((SYNC_MINUTES * 60))
    save
  done
) &

docker rm -f hero-train > /dev/null 2>&1
docker run --name hero-train --gpus all --shm-size=4g \
  -v "$WORK/runs:/runs" \
  -e SCRIPT="$SCRIPT" -e SETTINGS="$SETTINGS" -e RUN_FOLDER="/runs/$RUN_NAME" \
  hero-train
finish "training ended with status $?"
