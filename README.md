# Law Clerk

A web app for trademark and patent litigation in the federal courts. Its first feature checks the
citations in a brief.

## What the citation check does

Upload a Word, PDF or text brief. For each authority the report says:

- **Whether the case exists**, and whether it is the case you named, using CourtListener.
- **Whether the quotations match** word for word, honoring brackets and ellipses. It also flags a
  wrong pin page and language that comes from a dissent or concurrence.
- **Whether the case supports your point**, if you choose an AI model. The model must quote the
  opinion, and the app confirms that the quoted passage is really there.
- **Whether a statute section exists** in the Patent Act or the Lanham Act.

The report goes statement by statement. It prints each statement the brief supports with a citation,
exactly as the brief has it, then the passage from each cited opinion that best supports it. An AI
model picks that passage and the text shown is always the opinion's own. Without a model, the report
can show a passage only where the brief quotes the opinion. Statutes get no passage.

It does not say whether a case is still good law. It cannot look up Westlaw or Lexis numbers, U.S.P.Q.
citations, or PTAB and TTAB decisions, and it marks them "Not checked". It does not compare the court
named in a citation with the deciding court.

## What leaves the app

| Sent to | What |
| --- | --- |
| CourtListener | Citations such as "517 U.S. 370", never the brief's words |
| The AI company you choose | The opinion, plus the sentences around each citation |

The uploaded file is not kept. Its citations and the sentences around them stay until you delete the
check. Keys are encrypted before they are stored. Read each AI company's data retention terms before
using it with confidential work. Claude Opus 5.6, for one, requires 30-day retention.

## CourtListener limits

Each person needs their own [token](https://www.courtlistener.com/profile/api-token/). As of December
2026 a free account allows 5 requests a minute, 50 an hour and 125 a day, and
[memberships](https://free.law/membership/) raise that. A check uses about one request for each new
case, pauses when it reaches a limit and continues later. Opinions are saved, so repeat checks cost
little. See also the [allowed uses](https://free.law/membership/allowed-api-usage/).

## Run it on your own computer

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/).
2. Download the code and go into its folder. On a Mac, in Terminal:

   ```sh
   cd ~
   curl -L -o law-clerk.zip https://github.com/gtompkins98/law-clerk/archive/refs/heads/main.zip
   unzip law-clerk.zip
   cd Law-Clerk-main
   ```

   If the repository is private, download the zip from its GitHub page instead (Code, then Download ZIP).
3. Install what the app needs. Run this inside that folder:

   ```sh
   uv sync
   ```

4. Start the app:

   ```sh
   LAWCLERK_LOCAL=1 uv run uvicorn --factory lawclerk.app:create_app
   ```

5. Open http://127.0.0.1:8000, add your keys in Settings, then choose "Check citations".

Keep the Terminal window open while you use the app, and press Control-C there to stop it. To start it
again later, go back to the folder (`cd ~/Law-Clerk-main`) and repeat step 4.

"Failed to spawn: uvicorn" means the command ran outside the app's folder or before `uv sync` finished.

This mode has no sign-in and keeps its data, including your saved keys, in `.data/` inside the folder.

## Put it on Google Cloud Run

These steps have not been run yet. Set your own values first:

```sh
PROJECT=your-project-id
REGION=us-east1
BUCKET=$PROJECT-law-clerk
gcloud config set project $PROJECT
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  firestore.googleapis.com secretmanager.googleapis.com
gcloud firestore databases create --location=$REGION
gcloud storage buckets create gs://$BUCKET --location=$REGION \
  --uniform-bucket-level-access --public-access-prevention

gcloud iam service-accounts create law-clerk
ACCOUNT=law-clerk@$PROJECT.iam.gserviceaccount.com
gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$ACCOUNT --role=roles/datastore.user
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member=serviceAccount:$ACCOUNT \
  --role=roles/storage.objectUser

python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode(),end="")' |
  gcloud secrets create encryption-key --data-file=-
python3 -c 'import secrets;print(secrets.token_urlsafe(48),end="")' |
  gcloud secrets create session-secret --data-file=-
for NAME in encryption-key session-secret; do
  gcloud secrets add-iam-policy-binding $NAME --member=serviceAccount:$ACCOUNT \
    --role=roles/secretmanager.secretAccessor
done
```

In the Google Cloud console, create an OAuth client of type "Web application" and copy its client ID.
Then deploy, listing who may sign in (separate several addresses with commas):

```sh
CLIENT_ID=your-client-id.apps.googleusercontent.com
EMAILS=you@example.com
gcloud run deploy law-clerk --source . --region $REGION --service-account $ACCOUNT \
  --allow-unauthenticated --timeout 900 --memory 1Gi --max-instances 3 \
  --set-env-vars "^;^GOOGLE_CLOUD_PROJECT=$PROJECT;CACHE_BUCKET=$BUCKET;GOOGLE_CLIENT_ID=$CLIENT_ID;ALLOWED_EMAILS=$EMAILS" \
  --set-secrets ENCRYPTION_KEY=encryption-key:latest,SESSION_SECRET=session-secret:latest
```

Add the address it prints to the OAuth client's "Authorized JavaScript origins".
`--allow-unauthenticated` lets the sign-in page load; the app itself turns away anyone not listed.

## Work on the code

```sh
uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run mypy lawclerk
```

To test storage against Firestore too, start the Firestore emulator and set `FIRESTORE_EMULATOR_HOST`.
To offer another AI model, add a line to `MODELS` in `lawclerk/models.py`.
