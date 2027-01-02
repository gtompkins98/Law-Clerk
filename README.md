# Law Clerk

A web app for trademark and patent litigation in the federal courts. It keeps documents by client, matter
and task, checks the citations in a brief, and answers legal questions.

## Clients, matters and documents

Each client has matters, each matter has tasks such as a motion, and each task has documents with their
citation reports. The menu on the left chooses among them and shows the first page of each document. A document
can also be in a matter with no task, or stay unfiled.

"Add document" lists the client's other documents, with "New document" at the end. Choosing one from the list
puts the same document, with the same reports, in the open task as well as where it was. If any matter it is in
is set to "No AI", it is kept from AI everywhere. Deleting a matter keeps a document that is also in another.

The picture of a PDF is its real first page. Word and text files have no fixed pages, so theirs is laid out
from the document's own words and is only close.

A new client or matter can start with a stand-in name. When you add a document, an AI model you choose can
fill in the client, matter name, court, case number and kind of case. It fills in only blanks and stand-in
names, and marks what it filled in so you can correct it. If the document names a client you already have,
the matter moves to that client.

A matter set to "No AI" is never sent to an AI company, for filling in details, for checking citations or
for a legal question.

Deleting a client or matter deletes everything in it. Deleting a task keeps its documents in the matter. There
is no undo.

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

## Asking a legal question

Type a question, pick an AI model, and choose whether it can use CourtListener.

- **With CourtListener**, the model searches, picks up to 6 cases and reads each in full. The answer shows the
  passages behind each paragraph. The app confirms that every passage is really in the opinion, and marks any
  paragraph with no case behind it and any case the answer names but did not read.
- **Without it**, the model answers from its own knowledge. It can be wrong or make up a case, and the page says so.

You can ask follow-up questions, and file a question under a matter. The model is then told the matter's court
and kind of case, but no names, and it does not read the matter's documents. It does not check whether a case
is still good law, and it does not search statutes, rules, or PTAB and TTAB decisions.

One question uses up to about 15 CourtListener requests, more when a case has separate opinions.

## What leaves the app

| Sent to | What |
| --- | --- |
| CourtListener, for a citation check | Citations such as "517 U.S. 370", never the brief's words |
| CourtListener, for a legal question | Searches the AI model writes from your question. It is told to leave out names and identifying facts, but they can echo your words |
| The AI company you choose | The opinion, plus the sentences around each citation |
| The AI company you choose, when it fills in details | The beginning and end of the document (up to 12,000 characters) |
| The AI company you choose, for a legal question | The question, any earlier ones it follows with their answers, the matter's court and kind of case, and the cases it reads |

Uploaded files, reports, questions and answers stay until you delete them. Online they are in your Google Cloud project: files
in the storage bucket, the rest in Firestore. On your own computer they are in `.data/`, and are not
encrypted beyond what the computer itself does. Keys are encrypted before they are stored. Read each AI company's data retention terms before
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

5. Open http://127.0.0.1:8000, add your keys in Settings, then add a client or choose "Check citations".

Keep the Terminal window open while you use the app, and press Control-C there to stop it. To start it
again later, go back to the folder (`cd ~/Law-Clerk-main`) and repeat step 4.

"Failed to spawn: uvicorn" means the command ran outside the app's folder or before `uv sync` finished.

This mode has no sign-in and keeps its data, including your documents and saved keys, in `.data/` inside the folder.

## Put it on Google Cloud Run

`deploy.sh` does the work. It runs in Google Cloud Shell, a terminal inside your browser, so nothing is
installed on your computer. You need a Google Cloud project with billing linked.

1. Open [Cloud Shell](https://shell.cloud.google.com/?show=terminal), signed in as the owner of the project.
   Choose Authorize if it asks.
2. Paste this line and press Return:

   ```sh
   git clone https://github.com/gtompkins98/law-clerk.git && cd law-clerk && ./deploy.sh
   ```

3. Answer its questions. It asks which project to use, then walks you through creating a Google sign-in ID.
4. When it prints "Law Clerk is online", open the address, sign in, and add your keys in Settings. Checks and
   keys saved on your own computer do not move over.

Only the Google account that ran the script can sign in. To change the list, name everyone who should have
access, including yourself:

```sh
cd ~/law-clerk && EMAILS=you@example.com,colleague@example.com ./deploy.sh
```

To put a newer version online:

```sh
cd ~/law-clerk && git pull && ./deploy.sh
```

After the first time, add `PROJECT=your-project-id` before `./deploy.sh` to skip the project question.

The script creates a Firestore database, a private storage bucket for your documents and saved court opinions, two secrets,
and two service accounts with only the access they need. The app shuts down when nobody is using it, so the
first visit after a quiet spell takes a few seconds longer. Do not delete the secret
`law-clerk-encryption-key`: saved keys cannot be read without it.

## Work on the code

```sh
uv run pytest && uv run ruff check . && uv run ruff format --check . && uv run mypy lawclerk
```

To test storage against Firestore too, start the Firestore emulator and set `FIRESTORE_EMULATOR_HOST`.
To offer another AI model, add a line to `MODELS` in `lawclerk/models.py`.
