# GCP Serverless Deployment Runbook — `fx-schedule-runner`

Copy-pasteable deployment guide for running `fx-signal-reader`'s live `fx-schedule` workflow on Google Cloud Platform's **\$0.00/month** Always Free serverless stack (Cloud Run + Cloud Scheduler + Firestore Native + Secret Manager + Artifact Registry), matching every locked decision in [gcp-fx-schedule-design.md](file:///Users/albert/Projects/fx-signal-reader/docs/gcp-fx-schedule-design.md).

---

## 1. Set Shell Variables

Run these exports once in your terminal session (macOS/Linux `bash` or `zsh`). Replace the `<...>` placeholders with your actual values.

```bash
export PROJECT_ID="<your-gcp-project-id>"
export REGION="us-west1"
export FIRESTORE_LOCATION="nam5"
export SERVICE_NAME="fx-schedule-runner"
export AR_REPO="fx-runner"
export IMAGE_NAME="fx-schedule-runner"
export IMAGE_TAG="$(git rev-parse --short HEAD)"
export IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}/${IMAGE_NAME}:${IMAGE_TAG}"
export SCHEDULER_SA_NAME="fx-scheduler-invoker"
export SCHEDULER_SA_EMAIL="${SCHEDULER_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export FX_PAIR="USD/JPY"
export TELEGRAM_CHAT_ID="<your-telegram-chat-id>"
export AUTO_APPROVE="true"
export REGIME_OVERRIDES_JSON='{"RISK_ON":{"risk_pct":1.0,"sl_pips":80,"tp_pips":160},"TRANSITIONAL":{"risk_pct":4.0,"sl_pips":120,"tp_pips":240}}'
export FRED_API_KEY="<optional-fred-api-key>"

gcloud config set project "${PROJECT_ID}"
```

*(Note: `REGION="us-west1"` is Always Free for Cloud Run & Artifact Registry. `FIRESTORE_LOCATION` can be `"nam5"` for US multi-region or `"us-west1"` for single-region. Leave `FRED_API_KEY` empty if unused. Inline comments are omitted so blocks paste cleanly into `zsh`.)*

---

## 2. Enable Required GCP APIs

```bash
gcloud services enable \
  run.googleapis.com \
  cloudscheduler.googleapis.com \
  firestore.googleapis.com \
  secretmanager.googleapis.com \
  artifactregistry.googleapis.com \
  iamcredentials.googleapis.com
```

> If you build remotely with Cloud Build instead of local Docker, also enable `cloudbuild.googleapis.com`.

---

## 3. Create Firestore Database (Native Mode)

```bash
gcloud firestore databases create \
  --database="(default)" \
  --location="${FIRESTORE_LOCATION}" \
  --type=firestore-native
```

Verify the database exists:

```bash
gcloud firestore databases describe --database="(default)"
```

---

## 4. Create Artifact Registry Repo & Cleanup Policy

Artifact Registry has a **0.5 GB** Always Free cap. Attach a cleanup policy immediately so only the **latest 2 images** are retained and older layers are automatically deleted.

```bash
gcloud artifacts repositories create "${AR_REPO}" \
  --repository-format=docker \
  --location="${REGION}" \
  --description="Cloud Run images for fx-schedule-runner"

cat <<'EOF' > /tmp/ar-cleanup-policy.json
[
  {
    "name": "delete-old-untagged-and-extra-versions",
    "action": { "type": "Delete" },
    "condition": {
      "tagState": "ANY"
    }
  },
  {
    "name": "keep-latest-2-versions",
    "action": { "type": "Keep" },
    "mostRecentVersions": {
      "keepCount": 2
    }
  }
]
EOF

gcloud artifacts repositories set-cleanup-policies "${AR_REPO}" \
  --location="${REGION}" \
  --policy=/tmp/ar-cleanup-policy.json \
  --no-dry-run

rm -f /tmp/ar-cleanup-policy.json
```

---

## 5. Create Secret Manager Secrets

Secret Manager allows **6 active secret versions per billing account** on the Always Free tier. Creating `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, and optionally `FRED_API_KEY` uses only 2–3 versions.

```bash
# Generate a strong random webhook secret for X-Telegram-Bot-Api-Secret-Token
export TELEGRAM_WEBHOOK_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
echo "Save this webhook secret locally for Step 10: ${TELEGRAM_WEBHOOK_SECRET}"

# Create TELEGRAM_BOT_TOKEN
printf '%s' "<your-telegram-bot-token>" | gcloud secrets create TELEGRAM_BOT_TOKEN \
  --replication-policy="automatic" \
  --data-file=-

# Create TELEGRAM_WEBHOOK_SECRET
printf '%s' "${TELEGRAM_WEBHOOK_SECRET}" | gcloud secrets create TELEGRAM_WEBHOOK_SECRET \
  --replication-policy="automatic" \
  --data-file=-

# Optional: Create FRED_API_KEY (skip if not using FRED)
if [ -n "${FRED_API_KEY}" ] && [ "${FRED_API_KEY}" != "<optional-fred-api-key>" ]; then
  printf '%s' "${FRED_API_KEY}" | gcloud secrets create FRED_API_KEY \
    --replication-policy="automatic" \
    --data-file=-
fi
```

### Rotating a Secret (Staying Under 6 Active Versions)

Always destroy the prior version after adding a new one:

```bash
# Example: rotate TELEGRAM_BOT_TOKEN
export SECRET_NAME="TELEGRAM_BOT_TOKEN"

# 1. Note current active version(s)
gcloud secrets versions list "${SECRET_NAME}" --filter="state=ENABLED"

# 2. Add new version
printf '%s' "<new-secret-value>" | gcloud secrets versions add "${SECRET_NAME}" --data-file=-

# 3. Redeploy/update Cloud Run to pick up :latest (new revisions mount the new version)
gcloud run services update "${SERVICE_NAME}" --region="${REGION}"

# 4. Destroy old version number (replace OLD_VERSION with the previous number, e.g., 1)
gcloud secrets versions destroy OLD_VERSION --secret="${SECRET_NAME}" --quiet
```

---

## 6. Create Scheduler Invoker Service Account

Per locked decision Q5, `/tick` and `/admin/bootstrap` verify a Google-signed OIDC bearer token against `TICK_OIDC_AUDIENCE` and `TICK_ALLOWED_SA_EMAIL`.

```bash
gcloud iam service-accounts create "${SCHEDULER_SA_NAME}" \
  --display-name="FX Schedule Runner Cloud Scheduler Invoker"
```

After deploying the Cloud Run service (Step 7), grant `roles/run.invoker` to this service account (or grant it now at project/service scope):

```bash
gcloud run services add-iam-policy-binding "${SERVICE_NAME}" \
  --region="${REGION}" \
  --member="serviceAccount:${SCHEDULER_SA_EMAIL}" \
  --role="roles/run.invoker"
```

> **Tip:** The default Compute Engine runtime service account used by Cloud Run (`<PROJECT_NUMBER>-compute@developer.gserviceaccount.com`) needs `roles/datastore.user` (Firestore read/write) and `roles/secretmanager.secretAccessor` (to mount secrets). Grant them if not already present:
> ```bash
> export PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
> export RUNTIME_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
>
> gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
>   --member="serviceAccount:${RUNTIME_SA}" \
>   --role="roles/datastore.user"
>
> gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
>   --member="serviceAccount:${RUNTIME_SA}" \
>   --role="roles/secretmanager.secretAccessor"
> ```

---

## 7. Build, Push & Deploy to Cloud Run

### Option A: Local Docker (linux/amd64)

```bash
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet

docker build \
  --platform linux/amd64 \
  -f Dockerfile.cloud \
  -t "${IMAGE_URI}" \
  .

docker push "${IMAGE_URI}"
```

### Option B: Cloud Build (No Local Docker Required)

```bash
gcloud builds submit \
  --region="${REGION}" \
  --tag="${IMAGE_URI}" \
  --config=<(cat <<EOF
steps:
  - name: 'gcr.io/cloud-builders/docker'
    args: ['build', '-f', 'Dockerfile.cloud', '-t', '${IMAGE_URI}', '.']
images:
  - '${IMAGE_URI}'
EOF
)
```

### Deploy Cloud Run Service

Set secrets list (include `FRED_API_KEY=FRED_API_KEY:latest` only if you created that secret):

```bash
export SET_SECRETS="TELEGRAM_BOT_TOKEN=TELEGRAM_BOT_TOKEN:latest,TELEGRAM_WEBHOOK_SECRET=TELEGRAM_WEBHOOK_SECRET:latest"
# Uncomment if FRED_API_KEY was created in Step 5:
# export SET_SECRETS="${SET_SECRETS},FRED_API_KEY=FRED_API_KEY:latest"

gcloud run deploy "${SERVICE_NAME}" \
  --image="${IMAGE_URI}" \
  --region="${REGION}" \
  --platform=managed \
  --allow-unauthenticated \
  --min-instances=0 \
  --max-instances=1 \
  --cpu=1 \
  --memory=512Mi \
  --timeout=300 \
  --set-secrets="${SET_SECRETS}" \
  --set-env-vars="^::^FX_PAIR=${FX_PAIR}::TELEGRAM_CHAT_ID=${TELEGRAM_CHAT_ID}::AUTO_APPROVE=${AUTO_APPROVE}::TICK_ALLOWED_SA_EMAIL=${SCHEDULER_SA_EMAIL}::REGIME_OVERRIDES_JSON=${REGIME_OVERRIDES_JSON}"
```

Fetch the deployed service URL and set `TICK_OIDC_AUDIENCE` to match it:

```bash
export SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" --region="${REGION}" --format='value(status.url)')"
echo "SERVICE_URL=${SERVICE_URL}"

gcloud run services update "${SERVICE_NAME}" \
  --region="${REGION}" \
  --update-env-vars="TICK_OIDC_AUDIENCE=${SERVICE_URL}"
```

Now bind `roles/run.invoker` for the scheduler service account (Step 6):

```bash
gcloud run services add-iam-policy-binding "${SERVICE_NAME}" \
  --region="${REGION}" \
  --member="serviceAccount:${SCHEDULER_SA_EMAIL}" \
  --role="roles/run.invoker"
```

---

## 8. Bootstrap Firestore Rolling Buffers (Run Once)

Call `POST /admin/bootstrap` once with a valid Google-signed OIDC identity token whose `email` claim matches `${SCHEDULER_SA_EMAIL}` to seed 250 daily OHLCV bars and 30+ days of yield history from upstream feeds (no local SQLite upload required):

```bash
gcloud iam service-accounts add-iam-policy-binding "${SCHEDULER_SA_EMAIL}" \
  --member="user:<your-google-account-email>" \
  --role="roles/iam.serviceAccountTokenCreator"

export ID_TOKEN="$(gcloud auth print-identity-token \
  --impersonate-service-account="${SCHEDULER_SA_EMAIL}" \
  --audiences="${SERVICE_URL}" \
  --include-email)"

curl -fsS -X POST "${SERVICE_URL}/admin/bootstrap" \
  -H "Authorization: Bearer ${ID_TOKEN}" \
  -H "Content-Type: application/json" | python3 -m json.tool
```

> **Important:** `--include-email` is required when calling `gcloud auth print-identity-token --impersonate-service-account=...`, because `gcloud` omits the `email` claim by default (Cloud Scheduler includes it automatically). If `print-identity-token` returns `403`, wait 15–30 seconds for IAM propagation and re-run.

---

## 9. Create Cloud Scheduler Job

Create a single Always Free Cloud Scheduler job firing every 5 minutes Monday–Friday (`*/5 * * * 1-5`, UTC) targeting `POST /tick` with an OIDC token:

```bash
gcloud scheduler jobs create http fx-schedule-tick \
  --location="${REGION}" \
  --schedule="*/5 * * * 1-5" \
  --time-zone="UTC" \
  --uri="${SERVICE_URL}/tick" \
  --http-method=POST \
  --oidc-service-account-email="${SCHEDULER_SA_EMAIL}" \
  --oidc-token-audience="${SERVICE_URL}" \
  --attempt-deadline=180s
```

Trigger an immediate test run:

```bash
gcloud scheduler jobs run fx-schedule-tick --location="${REGION}"
```

---

## 10. Register Telegram Webhook

Register `POST /webhook` with the `secret_token` created in Step 5 so Telegram includes `X-Telegram-Bot-Api-Secret-Token` on every update:

```bash
export BOT_TOKEN="$(gcloud secrets versions access latest --secret=TELEGRAM_BOT_TOKEN)"
export WEBHOOK_SECRET="$(gcloud secrets versions access latest --secret=TELEGRAM_WEBHOOK_SECRET)"

curl -fsS -X POST "https://api.telegram.org/bot${BOT_TOKEN}/setWebhook" \
  -H "Content-Type: application/json" \
  -d "{
    \"url\": \"${SERVICE_URL}/webhook\",
    \"secret_token\": \"${WEBHOOK_SECRET}\",
    \"allowed_updates\": [\"message\"]
  }" | python3 -m json.tool

# Confirm webhook registration
curl -fsS "https://api.telegram.org/bot${BOT_TOKEN}/getWebhookInfo" | python3 -m json.tool
```

---

## 11. Quick Verification Checklist

- [ ] **Health / unauthenticated rejection:** `curl -i -X POST "${SERVICE_URL}/tick"` returns `401` or `403`.
- [ ] **Webhook secret rejection:** `curl -i -X POST "${SERVICE_URL}/webhook" -H "Content-Type: application/json" -d '{}'` returns `401` or `403`.
- [ ] **Bootstrap succeeded:** `POST /admin/bootstrap` returned HTTP `200` and populated Firestore Rolling Buffers.
- [ ] **Scheduler tick succeeded:** `gcloud scheduler jobs run fx-schedule-tick --location="${REGION}"` succeeds with no errors in Cloud Run logs:
  ```bash
  gcloud run services logs read "${SERVICE_NAME}" --region="${REGION}" --limit=50
  ```
- [ ] **Telegram command works:** Send `/summary now` in your authorized Telegram chat and verify a formatted summary arrives showing current schedule settings.
- [ ] **Artifact Registry cleanup active:** `gcloud artifacts repositories list-cleanup-policies "${AR_REPO}" --location="${REGION}"` shows `keepCount: 2`.
- [ ] **Secret versions count <= 6:**
  ```bash
  for s in TELEGRAM_BOT_TOKEN TELEGRAM_WEBHOOK_SECRET FRED_API_KEY; do
    echo "=== ${s} ==="
    gcloud secrets versions list "${s}" --filter="state=ENABLED" 2>/dev/null || true
  done
  ```

---

## 12. Cost Guard Summary (\$0.00/month Target)

| Service | Always Free Limit | Expected Usage | Guardrail |
| :--- | :--- | :--- | :--- |
| **Cloud Run** (`us-west1`) | 2M req, 180k vCPU-s, 360k GiB-s / mo | ~6,000 `/tick` req/mo + low webhook volume | `min-instances=0`, `max-instances=1`, `1` vCPU, `512Mi` |
| **Cloud Scheduler** | 3 jobs / billing account | 1 job (`*/5 * * * 1-5`) | Leaves 2 free slots unused |
| **Firestore (Native)** | 1 GiB storage, 50k reads/day, 20k writes/day | Rolling Buffers + delta-only news writes | Write `news/rolling_window` only on new `url_hash` |
| **Artifact Registry** | 0.5 GB storage / mo | ~150–300 MB for 1–2 slim images | Cleanup policy keeping only latest **2** versions |
| **Secret Manager** | 6 active versions / billing account | 2–3 active versions | Destroy old version immediately on rotation |
| **Compute Engine** | 1 `e2-micro` (not used) | 0 VMs (\$0 external IPv4 cost) | Fully serverless |
