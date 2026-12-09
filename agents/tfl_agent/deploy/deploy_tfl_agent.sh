#!/bin/bash

# --- Start of Script ---

# 1. Check for Active Google Cloud Authentication
echo "--- Checking Google Cloud Authentication Status ---"

gcloud auth print-access-token --quiet > /dev/null 2>&1

if [ $? -ne 0 ]; then
    echo "❌ ERROR: You are not authenticated with gcloud."
    echo "🚨 Please run the following command to log in, then re-run this script:"
    echo "   gcloud auth login"
    exit 1
fi

echo "✅ Authentication successful. Proceeding with deployment..."

# ---

# 2. Define Variables
# NOTE: Values are read from your shell environment if set, with defaults below.

GOOGLE_CLOUD_PROJECT="${GOOGLE_CLOUD_PROJECT:-datascience-projects}"
CLOUD_RUN_REGION="us-central1"
GOOGLE_CLOUD_LOCATION="${GOOGLE_CLOUD_LOCATION:-global}"

SERVICE_NAME="tfl-agent-service"

GOOGLE_GENAI_USE_VERTEXAI="${GOOGLE_GENAI_USE_VERTEXAI:-True}"
GMAIL_SENDER_EMAIL="${GMAIL_SENDER_EMAIL:-mmistroni@gmail.com}"
GMAIL_SMTP_HOST="${GMAIL_SMTP_HOST:-smtp.gmail.com}"
GMAIL_SMTP_PORT="${GMAIL_SMTP_PORT:-587}"
GMAIL_SENDER_NAME="${GMAIL_SENDER_NAME:-TfL Journey Monitor}"

# Pick password from EMAIL_PASSWORD or GMAIL_APP_PASSWORD (stripping spaces if pasted as 4x4)
GMAIL_PASS_RAW="${EMAIL_PASSWORD:-${GMAIL_APP_PASSWORD:-}}"
GMAIL_PASS_CLEAN="$(printf '%s' "$GMAIL_PASS_RAW" | tr -d '[:space:]')"

if [ -z "$GMAIL_PASS_CLEAN" ]; then
    echo "❌ ERROR: EMAIL_PASSWORD (or GMAIL_APP_PASSWORD) is not set in the environment."
    echo "   Export it first, e.g.: export EMAIL_PASSWORD='your-16-char-app-password'"
    exit 1
fi

# 3. Check and Print Variables for Confirmation
echo ""
echo "--- Deployment Configuration ---"
echo "Project:           $GOOGLE_CLOUD_PROJECT"
echo "Cloud Run Region:  $CLOUD_RUN_REGION"
echo "Vertex Location:   $GOOGLE_CLOUD_LOCATION"
echo "Service:           $SERVICE_NAME"
echo "--- Environment Variables to be set on Cloud Run service ---"
echo "  GOOGLE_CLOUD_PROJECT:       $GOOGLE_CLOUD_PROJECT"
echo "  GOOGLE_CLOUD_LOCATION:      $GOOGLE_CLOUD_LOCATION"
echo "  GOOGLE_GENAI_USE_VERTEXAI:  $GOOGLE_GENAI_USE_VERTEXAI"
echo "  GMAIL_SENDER_EMAIL:         $GMAIL_SENDER_EMAIL"
echo "  GMAIL_SMTP_HOST:            $GMAIL_SMTP_HOST"
echo "  GMAIL_SMTP_PORT:            $GMAIL_SMTP_PORT"
echo "  GMAIL_SENDER_NAME:          $GMAIL_SENDER_NAME"
echo "  EMAIL_PASSWORD:             [SET]"
echo "===--------------------------------"

# 4. Construct the Environment Variables String for the gcloud command
ENV_VARS_STRING="GOOGLE_CLOUD_PROJECT=$GOOGLE_CLOUD_PROJECT,GOOGLE_CLOUD_LOCATION=$GOOGLE_CLOUD_LOCATION,GOOGLE_GENAI_USE_VERTEXAI=$GOOGLE_GENAI_USE_VERTEXAI,TFL_API_KEY=$TFL_API_KEY,GMAIL_SENDER_EMAIL=$GMAIL_SENDER_EMAIL,GMAIL_SMTP_HOST=$GMAIL_SMTP_HOST,GMAIL_SMTP_PORT=$GMAIL_SMTP_PORT,GMAIL_SENDER_NAME=$GMAIL_SENDER_NAME,EMAIL_PASSWORD=$GMAIL_PASS_CLEAN"

# 5. Execute the gcloud run deploy command
echo "Executing gcloud run deploy..."
gcloud run deploy "$SERVICE_NAME" \
  --source . \
  --region "$CLOUD_RUN_REGION" \
  --project "$GOOGLE_CLOUD_PROJECT" \
  --allow-unauthenticated \
  --set-env-vars="$ENV_VARS_STRING" \
  --platform managed

# 6. Provide a Completion Message
if [ $? -eq 0 ]; then
  echo ""
  echo "✅ Deployment of $SERVICE_NAME to Google Cloud Run **successful**!"
else
  echo ""
  echo "❌ Deployment failed. Please check the error messages above."
fi

# --- End of Script ---