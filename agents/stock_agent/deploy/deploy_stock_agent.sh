#!/bin/bash

set -u

# --- Start of Script ---

# 1. Check for Active Google Cloud Authentication
echo "--- Checking Google Cloud Authentication Status ---"

# The 'gcloud auth print-access-token' command will fail if not logged in.
# We redirect output to /dev/null to keep the console clean.
if ! gcloud auth print-access-token --quiet > /dev/null 2>&1; then
    echo "❌ ERROR: You are not authenticated with gcloud."
    echo "🚨 Please run the following command to log in, then re-run this script:"
    echo "   gcloud auth login"
    exit 1
fi

echo "✅ Authentication successful. Proceeding with deployment..."

# ---

# 2. Define Variables
# NOTE: Values are read from your shell environment when set; otherwise defaults apply.

# GCP Project and regions
GOOGLE_CLOUD_PROJECT="${GOOGLE_CLOUD_PROJECT:-datascience-projects}"
CLOUD_RUN_REGION="${CLOUD_RUN_REGION:-us-central1}"
GOOGLE_CLOUD_LOCATION="${GOOGLE_CLOUD_LOCATION:-global}"

# Service Name (Used in the deploy command)
SERVICE_NAME="${SERVICE_NAME:-stock-agent-service}"

# Agent-Specific Environment Variables
GOOGLE_GENAI_USE_VERTEXAI="${GOOGLE_GENAI_USE_VERTEXAI:-true}"

# 3. Check and Print Variables for Confirmation
echo ""
echo "--- Deployment Configuration ---"
echo "Project:           $GOOGLE_CLOUD_PROJECT"
echo "Cloud Run Region:  $CLOUD_RUN_REGION"
echo "Gemini Location:   $GOOGLE_CLOUD_LOCATION"
echo "Service:           $SERVICE_NAME"
echo "--- Environment Variables to be set on Cloud Run service ---"
echo "  GOOGLE_CLOUD_PROJECT:       $GOOGLE_CLOUD_PROJECT"
echo "  GOOGLE_CLOUD_LOCATION:      $GOOGLE_CLOUD_LOCATION"
echo "  GOOGLE_GENAI_USE_VERTEXAI:  $GOOGLE_GENAI_USE_VERTEXAI"
echo "--------------------------------"

# 4. Construct the Environment Variables String for the gcloud command
ENV_VARS_STRING="GOOGLE_CLOUD_PROJECT=${GOOGLE_CLOUD_PROJECT},GOOGLE_CLOUD_LOCATION=${GOOGLE_CLOUD_LOCATION},GOOGLE_GENAI_USE_VERTEXAI=${GOOGLE_GENAI_USE_VERTEXAI}"

# 5. Execute the gcloud run deploy command
echo "Executing gcloud run deploy..."
if gcloud run deploy "$SERVICE_NAME" \
  --source . \
  --region "$CLOUD_RUN_REGION" \
  --project "$GOOGLE_CLOUD_PROJECT" \
  --allow-unauthenticated \
  --set-env-vars="$ENV_VARS_STRING" \
  --platform managed; then
    echo ""
    echo "✅ Deployment of $SERVICE_NAME to Google Cloud Run successful!"
else
    echo ""
    echo "❌ Deployment failed. Please check the error messages above."
    exit 1
fi

# --- End of Script ---