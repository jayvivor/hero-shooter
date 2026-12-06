#!/bin/bash
# For a Google Cloud machine (not used by infra/terraform, which is for RunPod).
# Runs when the machine is being stopped, including when Google takes back a
# spot machine (about 30 seconds' notice). Ask the training script to save,
# then copy what there is to the bucket.
exec >> /var/log/hero.log 2>&1
echo "==== machine stopping $(date -u)"
attribute() {
  curl -sf -H "Metadata-Flavor: Google" "http://metadata.google.internal/computeMetadata/v1/instance/attributes/$1"
}
BUCKET=$(attribute hero-bucket)
RUN_NAME=$(attribute hero-run-name)
if docker ps --format '{{.Names}}' | grep -q '^hero-train$'; then
  docker kill --signal INT hero-train       # the same as Ctrl+C: the script saves and exits
  timeout 12 docker wait hero-train
fi
gcloud storage rsync --recursive --exclude='.*\.saving\..*' "/opt/hero/runs/$RUN_NAME" "gs://$BUCKET/runs/$RUN_NAME"
gcloud storage cp /var/log/hero.log "gs://$BUCKET/logs/$RUN_NAME.log"
