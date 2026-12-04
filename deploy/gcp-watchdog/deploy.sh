#!/usr/bin/env bash
# Provision or update Anteroom's external GCP hosted watchdog & uptime alerts (#2373).
#
# Idempotent: safe to re-run after changing watchdog.py or rotating secrets.
# Strictly read-only against production Fly Machines and myanteroom.com.
#
# Required env vars:
#   GCP_PROJECT_ID       Target Google Cloud project ID
# Optional env vars:
#   GCP_REGION           Default: us-west1 (Always Free GCS/Cloud Run region)
#   OPERATOR_EMAIL       Default: ccanizares@myanteroom.com
#   CONFIG_JSON_FILE     Path to JSON secret file containing:
#                        {"FLY_READONLY_TOKEN":"...","RESEND_API_KEY":"...","GITHUB_TOKEN":"..."}
#                        When omitted, the existing Secret Manager version is kept.
set -euo pipefail

: "${GCP_PROJECT_ID:?Set GCP_PROJECT_ID to your Google Cloud project ID}"
GCP_REGION="${GCP_REGION:-us-west1}"
OPERATOR_EMAIL="${OPERATOR_EMAIL:-ccanizares@myanteroom.com}"
CONFIG_JSON_FILE="${CONFIG_JSON_FILE:-}"

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
AR_REPO="anteroom-watchdog"
JOB_NAME="anteroom-hosted-watchdog"
SCHEDULER_NAME="anteroom-hosted-watchdog-5m"
SA_NAME="anteroom-watchdog"
SA_EMAIL="${SA_NAME}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
BUCKET_NAME="${GCP_PROJECT_ID}-anteroom-watchdog"
SECRET_NAME="anteroom-watchdog-config"
IMAGE_URI="${GCP_REGION}-docker.pkg.dev/${GCP_PROJECT_ID}/${AR_REPO}/watchdog:latest"

echo "==> Configuring project ${GCP_PROJECT_ID} (${GCP_REGION})"
gcloud config set project "${GCP_PROJECT_ID}" >/dev/null

echo "==> Enabling required GCP APIs"
gcloud services enable \
  run.googleapis.com \
  cloudscheduler.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  monitoring.googleapis.com \
  storage.googleapis.com \
  --project="${GCP_PROJECT_ID}"

echo "==> Ensuring least-privilege service account ${SA_EMAIL}"
if ! gcloud iam service-accounts describe "${SA_EMAIL}" --project="${GCP_PROJECT_ID}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${SA_NAME}" \
    --display-name="Anteroom Hosted Watchdog (read-only)" \
    --project="${GCP_PROJECT_ID}"
fi

echo "==> Ensuring GCS state bucket gs://${BUCKET_NAME}"
if ! gcloud storage buckets describe "gs://${BUCKET_NAME}" --project="${GCP_PROJECT_ID}" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${BUCKET_NAME}" \
    --project="${GCP_PROJECT_ID}" \
    --location="${GCP_REGION}" \
    --uniform-bucket-level-access \
    --public-access-prevention
fi
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/storage.objectAdmin" >/dev/null

echo "==> Ensuring Secret Manager secret ${SECRET_NAME}"
if ! gcloud secrets describe "${SECRET_NAME}" --project="${GCP_PROJECT_ID}" >/dev/null 2>&1; then
  gcloud secrets create "${SECRET_NAME}" \
    --replication-policy="automatic" \
    --project="${GCP_PROJECT_ID}"
fi
if [[ -n "${CONFIG_JSON_FILE}" ]]; then
  gcloud secrets versions add "${SECRET_NAME}" \
    --data-file="${CONFIG_JSON_FILE}" \
    --project="${GCP_PROJECT_ID}" >/dev/null
fi
gcloud secrets add-iam-policy-binding "${SECRET_NAME}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/secretmanager.secretAccessor" \
  --project="${GCP_PROJECT_ID}" >/dev/null

echo "==> Ensuring Artifact Registry repo ${AR_REPO}"
if ! gcloud artifacts repositories describe "${AR_REPO}" \
  --location="${GCP_REGION}" --project="${GCP_PROJECT_ID}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" \
    --repository-format=docker \
    --location="${GCP_REGION}" \
    --project="${GCP_PROJECT_ID}"
fi

echo "==> Building watchdog container via Cloud Build"
STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "${STAGE_DIR}"' EXIT
mkdir -p "${STAGE_DIR}/.github/scripts" "${STAGE_DIR}/deploy/gcp-watchdog"
cp "${REPO_ROOT}/.github/scripts/hosted-health-signal.py" "${STAGE_DIR}/.github/scripts/"
cp "${REPO_ROOT}/deploy/gcp-watchdog/Dockerfile" "${REPO_ROOT}/deploy/gcp-watchdog/watchdog.py" "${STAGE_DIR}/deploy/gcp-watchdog/"
cat >"${STAGE_DIR}/cloudbuild.yaml" <<EOF
steps:
  - name: 'gcr.io/cloud-builders/docker'
    args: ['build', '-f', 'deploy/gcp-watchdog/Dockerfile', '-t', '${IMAGE_URI}', '.']
images:
  - '${IMAGE_URI}'
EOF
gcloud builds submit "${STAGE_DIR}" \
  --config="${STAGE_DIR}/cloudbuild.yaml" \
  --project="${GCP_PROJECT_ID}" \
  --region="${GCP_REGION}"

echo "==> Deploying Cloud Run Job ${JOB_NAME}"
gcloud run jobs deploy "${JOB_NAME}" \
  --image="${IMAGE_URI}" \
  --region="${GCP_REGION}" \
  --project="${GCP_PROJECT_ID}" \
  --service-account="${SA_EMAIL}" \
  --cpu=1 \
  --memory=512Mi \
  --task-timeout=60s \
  --max-retries=0 \
  --set-env-vars="STATE_GCS_BUCKET=${BUCKET_NAME},OPERATOR_EMAIL=${OPERATOR_EMAIL}" \
  --set-secrets="WATCHDOG_CONFIG_JSON=${SECRET_NAME}:latest"

gcloud run jobs add-iam-policy-binding "${JOB_NAME}" \
  --region="${GCP_REGION}" \
  --project="${GCP_PROJECT_ID}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/run.invoker" >/dev/null

echo "==> Ensuring 5-minute Cloud Scheduler trigger ${SCHEDULER_NAME}"
RUN_URI="https://${GCP_REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${GCP_PROJECT_ID}/jobs/${JOB_NAME}:run"
if gcloud scheduler jobs describe "${SCHEDULER_NAME}" \
  --location="${GCP_REGION}" --project="${GCP_PROJECT_ID}" >/dev/null 2>&1; then
  gcloud scheduler jobs update http "${SCHEDULER_NAME}" \
    --location="${GCP_REGION}" \
    --project="${GCP_PROJECT_ID}" \
    --schedule="*/5 * * * *" \
    --uri="${RUN_URI}" \
    --http-method=POST \
    --oauth-service-account-email="${SA_EMAIL}"
else
  gcloud scheduler jobs create http "${SCHEDULER_NAME}" \
    --location="${GCP_REGION}" \
    --project="${GCP_PROJECT_ID}" \
    --schedule="*/5 * * * *" \
    --uri="${RUN_URI}" \
    --http-method=POST \
    --oauth-service-account-email="${SA_EMAIL}"
fi

echo "==> Ensuring Cloud Monitoring email notification channel (${OPERATOR_EMAIL})"
CHANNEL_NAME="$(gcloud beta monitoring channels list \
  --project="${GCP_PROJECT_ID}" \
  --filter="type=\"email\" AND labels.email_address=\"${OPERATOR_EMAIL}\"" \
  --format="value(name)" | head -n 1)"
if [[ -z "${CHANNEL_NAME}" ]]; then
  CHANNEL_NAME="$(gcloud beta monitoring channels create \
    --project="${GCP_PROJECT_ID}" \
    --display-name="Anteroom Operator (${OPERATOR_EMAIL})" \
    --type=email \
    --channel-labels="email_address=${OPERATOR_EMAIL}" \
    --format="value(name)")"
fi
echo "    Channel: ${CHANNEL_NAME}"

echo "==> Ensuring Cloud Monitoring Uptime Check on https://myanteroom.com/api/ready"
UPTIME_NAME="$(gcloud monitoring uptime list-configs \
  --project="${GCP_PROJECT_ID}" \
  --filter="displayName=\"Anteroom hosted /api/ready\"" \
  --format="value(name)" | head -n 1)"
if [[ -z "${UPTIME_NAME}" ]]; then
  UPTIME_NAME="$(gcloud monitoring uptime create "Anteroom hosted /api/ready" \
    --project="${GCP_PROJECT_ID}" \
    --resource-type=uptime-url \
    --resource-labels="host=myanteroom.com,project_id=${GCP_PROJECT_ID}" \
    --protocol=https \
    --path="/api/ready" \
    --period=5 \
    --timeout=10 \
    --status-classes=2xx \
    --format="value(name)")"
fi
UPTIME_ID="${UPTIME_NAME##*/}"
echo "    Uptime check: ${UPTIME_NAME}"

echo "==> Ensuring Cloud Monitoring alert policy for /api/ready uptime"
if [[ -z "$(gcloud beta monitoring policies list --project="${GCP_PROJECT_ID}" \
  --filter="displayName=\"Anteroom /api/ready down\"" --format="value(name)")" ]]; then
  POLICY_JSON="$(mktemp)"
  cat >"${POLICY_JSON}" <<EOF
{
  "displayName": "Anteroom /api/ready down",
  "combiner": "OR",
  "conditions": [
    {
      "displayName": "/api/ready uptime check failing",
      "conditionThreshold": {
        "filter": "metric.type=\"monitoring.googleapis.com/uptime_check/check_passed\" AND resource.type=\"uptime_url\" AND metric.label.check_id=\"${UPTIME_ID}\"",
        "comparison": "COMPARISON_GT",
        "thresholdValue": 1,
        "duration": "300s",
        "aggregations": [
          {
            "alignmentPeriod": "300s",
            "perSeriesAligner": "ALIGN_NEXT_OLDER",
            "crossSeriesReducer": "REDUCE_COUNT_FALSE",
            "groupByFields": ["resource.label.host"]
          }
        ]
      }
    }
  ],
  "notificationChannels": ["${CHANNEL_NAME}"],
  "documentation": {
    "content": "External GCP uptime check for https://myanteroom.com/api/ready failed from multiple regions. See docs/hosted-production.md.",
    "mimeType": "text/markdown"
  }
}
EOF
  gcloud beta monitoring policies create --project="${GCP_PROJECT_ID}" --policy-from-file="${POLICY_JSON}" >/dev/null
  rm -f "${POLICY_JSON}"
fi

echo "==> Ensuring Cloud Monitoring alert policy for watchdog job failures"
if [[ -z "$(gcloud beta monitoring policies list --project="${GCP_PROJECT_ID}" \
  --filter="displayName=\"Anteroom hosted watchdog failed or flagged act-now\"" --format="value(name)")" ]]; then
  JOB_POLICY_JSON="$(mktemp)"
  cat >"${JOB_POLICY_JSON}" <<EOF
{
  "displayName": "Anteroom hosted watchdog failed or flagged act-now",
  "combiner": "OR",
  "conditions": [
    {
      "displayName": "Cloud Run Job ${JOB_NAME} execution failed",
      "conditionThreshold": {
        "filter": "metric.type=\"run.googleapis.com/job/completed_execution_count\" AND resource.type=\"cloud_run_job\" AND resource.label.job_name=\"${JOB_NAME}\" AND metric.label.result=\"failed\"",
        "comparison": "COMPARISON_GT",
        "thresholdValue": 0,
        "duration": "0s",
        "aggregations": [
          {
            "alignmentPeriod": "300s",
            "perSeriesAligner": "ALIGN_DELTA"
          }
        ]
      }
    }
  ],
  "notificationChannels": ["${CHANNEL_NAME}"],
  "documentation": {
    "content": "The external GCP hosted watchdog exited non-zero (act-now Fly/readiness signal or Resend delivery failure). Inspect Cloud Run Job logs and GitHub issues labeled hosted-watchdog.",
    "mimeType": "text/markdown"
  }
}
EOF
  gcloud beta monitoring policies create --project="${GCP_PROJECT_ID}" --policy-from-file="${JOB_POLICY_JSON}" >/dev/null
  rm -f "${JOB_POLICY_JSON}"
fi

echo "==> Done. Test once with:"
echo "    gcloud run jobs execute ${JOB_NAME} --region=${GCP_REGION} --project=${GCP_PROJECT_ID} --wait"
