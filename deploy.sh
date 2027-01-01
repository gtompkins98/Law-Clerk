#!/usr/bin/env bash
# Puts Law Clerk on Google Cloud Run, or updates it. Made for Google Cloud Shell. See README.md.
# It is safe to run again: it keeps what exists, and it never replaces the encryption key.
set -euo pipefail
cd "$(dirname "$0")"

SERVICE=law-clerk
REGION=${REGION:-us-east1}

say() { printf '\n%s\n' "$*"; }
stop() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }
exists() { "$@" >/dev/null 2>&1; }

# A new account or service can take a minute to be usable everywhere at Google.
retry() {
  local try output
  for try in 1 2 3 4 5 6 7 8; do
    if output=$("$@" 2>&1); then return 0; fi
    if [ "$try" -lt 8 ]; then sleep "${RETRY_WAIT:-10}"; fi
  done
  printf '%s\n' "$output" >&2
  stop "Google Cloud refused a step. The message is above."
}

# --- Which project ---------------------------------------------------------------------

ME=$(gcloud config get-value account 2>/dev/null || true)
[ -n "$ME" ] || stop "You are not signed in. Run this in Cloud Shell: https://shell.cloud.google.com"

if [ -z "${PROJECT:-}" ]; then
  say "Your Google Cloud projects:"
  gcloud projects list --format='table(name, projectId, projectNumber)'
  say "Type the PROJECT_ID (second column) of the project to use, then press Return:"
  read -r PROJECT
fi
NUMBER=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)' 2>/dev/null) ||
  stop "There is no project with the ID \"$PROJECT\". Run this again and copy the ID exactly."
export CLOUDSDK_CORE_PROJECT=$PROJECT CLOUDSDK_CORE_DISABLE_PROMPTS=1

say "Turning on the Google services the app needs. This can take a few minutes."
gcloud services enable cloudbilling.googleapis.com --quiet
if [ "$(gcloud billing projects describe "$PROJECT" --format='value(billingEnabled)')" != True ]; then
  stop "Billing is not on for $PROJECT. Link it at https://console.cloud.google.com/billing/linkedaccount?project=$PROJECT"
fi
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  firestore.googleapis.com secretmanager.googleapis.com storage.googleapis.com iam.googleapis.com

# --- Who may sign in -------------------------------------------------------------------

# Google gives every service this address, so it is known before the first deployment.
URL=https://$SERVICE-$NUMBER.$REGION.run.app

current() {
  gcloud run services describe "$SERVICE" --region "$REGION" --format=json 2>/dev/null | python3 -c '
import json, sys
try:
    env = json.load(sys.stdin)["spec"]["template"]["spec"]["containers"][0].get("env", [])
except ValueError:
    env = []
print(next((item.get("value", "") for item in env if item["name"] == sys.argv[1]), ""))' "$1"
}

CLIENT_ID=${CLIENT_ID:-$(current GOOGLE_CLIENT_ID || true)}
EMAILS=${EMAILS:-$(current ALLOWED_EMAILS || true)}
EMAILS=${EMAILS:-$ME}
EMAILS=${EMAILS// /}

if [ -z "$CLIENT_ID" ]; then
  cat <<TEXT

Now create the "Sign in with Google" ID. Leave this window open, and open this page in a new tab:

  https://console.cloud.google.com/auth/clients?project=$PROJECT

1. If it asks you to get started, do that first. Name the app Law Clerk, give your email, and choose
   External. Then come back to the page above.
2. Choose Create client, then the type "Web application".
3. Under "Authorized JavaScript origins" (not the redirect one), choose Add URI and paste:

  $URL

4. Choose Create, and copy the Client ID. It ends in .apps.googleusercontent.com

Paste the Client ID here, then press Return:
TEXT
  read -r CLIENT_ID
fi
CLIENT_ID=${CLIENT_ID//[[:space:]]/}
[[ $CLIENT_ID =~ ^[A-Za-z0-9_-]+\.apps\.googleusercontent\.com$ ]] ||
  stop "That is not a Client ID. It should end in .apps.googleusercontent.com. Run this again to retry."

# --- Storage, secrets and accounts -----------------------------------------------------

say "Setting up storage and secrets."
BUCKET=$PROJECT-law-clerk
RUNNER=law-clerk@$PROJECT.iam.gserviceaccount.com
BUILDER=law-clerk-build@$PROJECT.iam.gserviceaccount.com

exists gcloud firestore databases describe --database='(default)' ||
  retry gcloud firestore databases create --location="$REGION" --delete-protection
exists gcloud storage buckets describe "gs://$BUCKET" ||
  retry gcloud storage buckets create "gs://$BUCKET" --location="$REGION" \
    --uniform-bucket-level-access --public-access-prevention

# Without this, Google keeps a deleted file for another week. Deleting a client's document should delete it.
retry gcloud storage buckets update "gs://$BUCKET" --clear-soft-delete

exists gcloud iam service-accounts describe "$RUNNER" || retry gcloud iam service-accounts create law-clerk
exists gcloud iam service-accounts describe "$BUILDER" || retry gcloud iam service-accounts create law-clerk-build
retry gcloud projects add-iam-policy-binding "$PROJECT" --condition=None \
  --member="serviceAccount:$RUNNER" --role=roles/datastore.user
retry gcloud projects add-iam-policy-binding "$PROJECT" --condition=None \
  --member="serviceAccount:$BUILDER" --role=roles/run.builder
retry gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
  --member="serviceAccount:$RUNNER" --role=roles/storage.objectUser

# 32 random bytes in the form the app's encryption expects.
random_key() { python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode(), end="")'; }
for NAME in law-clerk-encryption-key law-clerk-session-secret; do
  exists gcloud secrets describe "$NAME" || retry gcloud secrets create "$NAME" --replication-policy=automatic
  # Only a secret with no value yet gets one. Replacing the key would make saved keys unreadable.
  VERSIONS=$(gcloud secrets versions list "$NAME" --format='value(name)')
  [ -n "$VERSIONS" ] || random_key | gcloud secrets versions add "$NAME" --data-file=-
  retry gcloud secrets add-iam-policy-binding "$NAME" \
    --member="serviceAccount:$RUNNER" --role=roles/secretmanager.secretAccessor
done

# --- The app ---------------------------------------------------------------------------

say "Building the app and putting it online. This usually takes several minutes."
deploy() {
  # The sign-in page has to load for anyone, so Google lets every visitor through and the app itself
  # turns away anyone who is not on the list.
  gcloud run deploy "$SERVICE" --source . --region "$REGION" --service-account "$RUNNER" \
    --build-service-account "projects/$PROJECT/serviceAccounts/$BUILDER" \
    --allow-unauthenticated --timeout 900 --memory 1Gi --cpu-boost --max-instances 3 \
    --set-env-vars "^;^GOOGLE_CLOUD_PROJECT=$PROJECT;CACHE_BUCKET=$BUCKET;GOOGLE_CLIENT_ID=$CLIENT_ID;ALLOWED_EMAILS=$EMAILS" \
    --set-secrets ENCRYPTION_KEY=law-clerk-encryption-key:latest,SESSION_SECRET=law-clerk-session-secret:latest
}
if ! deploy; then
  say "That did not work. New permissions can take a couple of minutes, so this will try once more."
  sleep "${DEPLOY_WAIT:-90}"
  deploy || stop "The app was not put online. Copy everything above and send it to Claude."
fi

say "Law Clerk is online: $URL"
echo "These people can sign in: $EMAILS"
echo "If Google says the address is not allowed yet, wait a few minutes and reload the page."
