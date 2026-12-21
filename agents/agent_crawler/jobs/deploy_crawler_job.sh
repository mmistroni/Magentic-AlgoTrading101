#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ID="${PROJECT_ID:?PROJECT_ID is required}"
REGION="${CLOUD_RUN_REGION:-us-central1}"
JOB_NAME="crawler-morning-trigger-job"
SERVICE_URL="https://crawler-agent-service-682143946483.us-central1.run.app"
IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/cloud-run-source-deploy/${JOB_NAME}:latest"

TMP_CFG="$(mktemp /tmp/cloudbuild-job.XXXXXX.yaml)"
trap 'rm -f "${TMP_CFG}"' EXIT

cat > "${TMP_CFG}" <<EOF
steps:
  - name: "gcr.io/cloud-builders/docker"
    args: ["build", "-t", "${IMAGE_URI}", "."]
images:
  - "${IMAGE_URI}"
EOF

gcloud builds submit "${SCRIPT_DIR}" \
  --project "${PROJECT_ID}" \
  --region "${REGION}" \
  --config "${TMP_CFG}"

gcloud run jobs deploy "${JOB_NAME}" \
  --image "${IMAGE_URI}" \
  --region "${REGION}" \
  --project "${PROJECT_ID}" \
  --set-env-vars="CRAWLER_SERVICE_URL=${SERVICE_URL},RECIPIENT_EMAIL=${RECIPIENT_EMAIL:-mmistroni@gmail.com}"