#!/usr/bin/env bash
set -euo pipefail

# --- 1. Authentication Check ---
if ! gcloud auth print-access-token --quiet > /dev/null 2>&1; then
    echo "ERROR: Run 'gcloud auth login' first."
    exit 1
fi

# --- 2. Variable Mapping ---
GCP_PROJECT="${PROJECT_ID:?PROJECT_ID is required}"
SERVICE_NAME="crawler-agent-service"
CLOUD_RUN_REGION="${CLOUD_RUN_REGION:-us-central1}"
VERTEX_LOCATION="${VERTEX_LOCATION:-global}" # Gemini 3.5 global endpoint
EMAIL_PASS="${EMAIL_PASSWORD:?EMAIL_PASSWORD (Gmail App Password) is required}"
SENDER_EMAIL="${SENDER_EMAIL:-mmistroni@gmail.com}"
RECIPIENT_EMAIL="${RECIPIENT_EMAIL:-mmistroni@gmail.com}"

# --- 3. Construct Environment Variables ---
ENV_VARS="GOOGLE_CLOUD_PROJECT=${GCP_PROJECT}"
ENV_VARS="${ENV_VARS},GOOGLE_CLOUD_LOCATION=${VERTEX_LOCATION}"
ENV_VARS="${ENV_VARS},GOOGLE_GENAI_USE_VERTEXAI=True"
ENV_VARS="${ENV_VARS},ADK_SEARCH_MODEL=${ADK_SEARCH_MODEL:-gemini-3.5-flash}"
ENV_VARS="${ENV_VARS},ADK_ROOT_MODEL=${ADK_ROOT_MODEL:-gemini-3.5-flash}"
ENV_VARS="${ENV_VARS},CRAWL4AI_LLM_PROVIDER=${CRAWL4AI_LLM_PROVIDER:-gemini/gemini-3.5-flash}"
ENV_VARS="${ENV_VARS},EMAIL_PASSWORD=${EMAIL_PASS}"
ENV_VARS="${ENV_VARS},SENDER_EMAIL=${SENDER_EMAIL}"
ENV_VARS="${ENV_VARS},RECIPIENT_EMAIL=${RECIPIENT_EMAIL}"
ENV_VARS="${ENV_VARS},DEDUPE_EMAILS=${DEDUPE_EMAILS:-false}"
ENV_VARS="${ENV_VARS},PLAYWRIGHT_BROWSERS_PATH=/ms-playwright"

echo "Deploying ${SERVICE_NAME} to ${CLOUD_RUN_REGION} (Vertex AI location: ${VERTEX_LOCATION}) with 2GiB RAM..."

gcloud run deploy "${SERVICE_NAME}" \
  --source . \
  --region "${CLOUD_RUN_REGION}" \
  --project "${GCP_PROJECT}" \
  --memory 2Gi \
  --allow-unauthenticated \
  --set-env-vars="${ENV_VARS}" \
  --platform managed

# Optional Secret Manager alternative (preferred over --set-env-vars for EMAIL_PASSWORD):
# --set-secrets="EMAIL_PASSWORD=crawler-gmail-app-password:latest"