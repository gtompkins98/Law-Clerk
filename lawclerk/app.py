"""The web application."""

# Annotations are left as they are here: FastAPI has to see the types defined inside create_app.
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from pydantic import BaseModel, StringConstraints
from starlette.middleware.sessions import SessionMiddleware

from .checker import LEASE_SECONDS, RULES, Checker, assess, new_records
from .citations import Extraction, extract
from .config import Config, from_environment
from .courtlistener import CourtListener, CourtListenerAccessError, CourtListenerError
from .details import AREAS, read_details
from .documents import DocumentError, read_document
from .library import Library, Place, places_of
from .models import BY_ID, MODELS, PROVIDERS, ModelAccessError, ModelError, test_key
from .research import MAX_READS, MAX_SEARCHES, Researcher, new_question
from .store import CloudStore, Record, SqliteStore, Store
from .thumbnail import first_page

HERE = Path(__file__).parent
MAX_UPLOAD = 25_000_000  # Cloud Run accepts requests of up to 32 MB
KEY_NAMES = {"courtlistener": "CourtListener", **PROVIDERS}


class KeyUpdate(BaseModel):
    service: str
    key: str


class Credential(BaseModel):
    credential: str


Line = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


class Named(BaseModel):
    name: Line = ""


class MatterUpdate(Named):
    client: str
    court: Line
    case_number: Line
    area: Literal["", "trademark", "patent", "both", "other"]
    ai: bool


class Placement(BaseModel):
    matter: str  # "", "new", a matter's id, or "matter/task"


class Move(Placement):
    source: str | None = None  # which of its places to move it from, if it has several


class ModelChoice(BaseModel):
    model: str


class FillRequest(ModelChoice):
    document: str


class NewQuestion(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)]
    model: str
    research: bool
    matter: str = ""
    thread: str = ""  # the question this one follows up on


class QuestionStep(BaseModel):
    finish: bool = False  # stop looking, and answer from what has been read


def create_app(config: Config | None = None, store: Store | None = None) -> FastAPI:
    config = config or from_environment()
    if store is None:
        store = (
            SqliteStore(config.data_dir / "lawclerk.db") if config.local else CloudStore(config.project, config.bucket)
        )
    vault = Fernet(config.encryption_key)
    templates = Jinja2Templates(HERE / "templates")
    app = FastAPI(title="Law Clerk", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=config.session_secret,
        session_cookie="lawclerk",
        max_age=14 * 24 * 3600,
        same_site="lax",
        https_only=not config.local,
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.middleware("http")
    async def protect(request: Request, call_next: Any) -> Response:
        # Browsers say where a request came from. Refuse changes that another site started.
        if request.method not in ("GET", "HEAD") and request.headers.get("sec-fetch-site", "same-origin") not in (
            "same-origin",
            "none",
        ):
            return JSONResponse({"detail": "This request came from another site."}, 403)
        response: Response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://accounts.google.com/gsi/client; "
            "style-src 'self' https://accounts.google.com/gsi/style; frame-src https://accounts.google.com/gsi/; "
            "connect-src 'self' https://accounts.google.com/gsi/; img-src 'self' data:; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if not request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-store"
        return response

    # --- Who is asking ----------------------------------------------------------------

    def current_user(request: Request) -> str:
        if config.local:
            return "local"
        user, email = request.session.get("user"), request.session.get("email", "")
        # Checked on every request, so taking someone off the list signs them out.
        if not user or email not in config.allowed_emails:
            raise HTTPException(401, "Sign in to continue.")
        return str(user)

    User = Annotated[str, Depends(current_user)]

    def owned(check_id: str, user: User) -> Record:
        check = store.get_check(check_id)
        if check is None or check["owner"] != user:
            raise HTTPException(404, "This check does not exist.")
        return check

    Owned = Annotated[Record, Depends(owned)]

    def library_for(user: User) -> Library:
        return Library(store, user)

    Books = Annotated[Library, Depends(library_for)]

    def find(books: Library, kind: str, item_id: str) -> Record:
        item = books.get(kind, item_id)
        if item is None:
            raise HTTPException(404, f"This {kind.removesuffix('s')} does not exist.")
        return item

    def owned_client(client_id: str, books: Books) -> Record:
        return find(books, "clients", client_id)

    def owned_matter(matter_id: str, books: Books) -> Record:
        return find(books, "matters", matter_id)

    def owned_task(task_id: str, books: Books) -> Record:
        return find(books, "tasks", task_id)

    def owned_document(document_id: str, books: Books) -> Record:
        return find(books, "documents", document_id)

    OwnedClient = Annotated[Record, Depends(owned_client)]
    OwnedMatter = Annotated[Record, Depends(owned_matter)]
    OwnedTask = Annotated[Record, Depends(owned_task)]
    OwnedDocument = Annotated[Record, Depends(owned_document)]

    def owned_question(question_id: str, books: Books) -> Record:
        return find(books, "questions", question_id)

    OwnedQuestion = Annotated[Record, Depends(owned_question)]

    @app.exception_handler(HTTPException)
    async def on_error(request: Request, error: HTTPException) -> Response:
        if error.status_code == 401 and not request.url.path.startswith("/api/"):
            return RedirectResponse("/sign-in", 303)
        return JSONResponse({"detail": error.detail}, error.status_code)

    def page(request: Request, name: str, **context: Any) -> HTMLResponse:
        email = "" if config.local else request.session.get("email", "")
        return templates.TemplateResponse(request, name, {"email": email, "local": config.local, **context})

    # --- The menu on the left ------------------------------------------------------------

    def written(place: Place) -> str:
        """A place as it is written in an address or a form. See Placement."""
        return "/".join(place) if place[1] else place[0]

    def at(document: Record, place: Place | None) -> Record:
        """The document with a query for its links, so that it opens in this place and not in its first."""
        first = place is None or place == places_of(document)[0]
        return document | {"query": "" if first or place is None else f"?in={written(place)}"}

    def menu(
        books: Library,
        document: Record | None,
        client: Record | None,
        matter: Record | None,
        task: str | None,
        place: str,
    ) -> Record:
        """What is chosen in each dropdown, and the documents to show under them. A task of "" is "No task yet"."""
        clients, matters, tasks, documents = books.clients(), books.matters(), books.tasks(), books.documents()
        in_matter = {task["id"]: task["matter"] for task in tasks}
        by_id = {m["id"]: m for m in matters}
        names = {t["id"]: t["name"] for t in tasks}
        spots: dict[str, list[Place]] = {}
        for item in documents:
            # A task can be deleted while something is being added to it.
            spots[item["id"]] = [(m, t if in_matter.get(t) == m else "") for m, t in places_of(item)]
        if document:
            known = spots.get(document["id"]) or [("", "")]
            matter_id, task = next((p for p in known if written(p) == place), known[0])
            matter = by_id.get(matter_id)
        here = matter["id"] if matter else ""
        mine = [(d, p) for d in documents for p in spots[d["id"]] if matter and p[0] == here]
        tasks_in = {m["id"]: [t for t in tasks if t["matter"] == m["id"]] for m in matters}
        choices = tasks_in.get(matter["id"], []) if matter else []
        if task is None or (task and in_matter.get(task) != (matter or {}).get("id")):
            task = mine[0][1][1] if mine else choices[0]["id"] if choices else ""
        unfiled = [d for d in documents if not d["matter"]]
        counts: dict[str, int] = {}
        for _, spot in mine:
            counts[spot[1]] = counts.get(spot[1], 0) + 1
        chosen = next((c for c in clients if c["id"] == matter["client"]), None) if matter else client
        shown = [at(d, p) for d, p in mine if p[1] == task]
        # What Add document offers: the client's other documents. With no task chosen, this matter's are already in it.
        skip = {d["id"] for d, p in mine if not task or p[1] == task}
        reuse = []
        for item in documents:
            if matter is None:
                break
            theirs = [p for p in spots[item["id"]] if p[0] in by_id and by_id[p[0]]["client"] == matter["client"]]
            if theirs and item["id"] not in skip:
                m, t = theirs[0]
                label = " › ".join([by_id[m]["name"], *([names[t]] if t else [])])
                blocked = item.get("no_ai") or not all(by_id[p[0]]["ai"] for p in spots[item["id"]] if p[0] in by_id)
                reuse.append({"id": item["id"], "title": item["title"], "where": label, "no_ai": blocked})
        elsewhere = [
            {
                "name": " › ".join([by_id[m]["name"], *([names[t]] if t else [])]),
                "query": f"?in={written((m, t))}",
            }
            for m, t in (spots.get(document["id"], []) if document else [])
            if m in by_id and (m, t) != (here, task)
        ]
        return {
            "clients": clients,
            "matters": matters,
            "tasks": choices,
            "client": chosen,
            "matter": matter,
            "task": next((t for t in choices if t["id"] == task), None),
            "counts": counts,
            "documents": shown,
            "reuse": reuse,
            "elsewhere": elsewhere,
            "place": written((here, task)),
            "unfiled": unfiled,
            "document": document,
            "tasks_in": tasks_in,
            "places": [(c, [m for m in matters if m["client"] == c["id"]]) for c in clients],
        }

    def shell(
        request: Request,
        name: str,
        books: Library,
        document: Record | None = None,
        client: Record | None = None,
        matter: Record | None = None,
        task: str | None = None,
        show_unfiled: bool = False,
        **context: Any,
    ) -> HTMLResponse:
        """A page with the menu beside it."""
        chosen = menu(books, document, client, matter, task, request.query_params.get("in", ""))
        chosen["show_unfiled"] = show_unfiled or bool(document and not chosen["matter"])
        given = {"document": document, "client": chosen["client"], "matter": chosen["matter"], "task": chosen["task"]}
        return page(
            request, name, menu=chosen, places=chosen["places"], tasks_in=chosen["tasks_in"], **given, **context
        )

    @app.get("/sign-in")
    def sign_in(request: Request) -> Response:
        if config.local:
            return RedirectResponse("/", 303)
        return page(request, "sign_in.html", client_id=config.google_client_id)

    @app.post("/api/sign-in")
    def finish_sign_in(request: Request, body: Credential) -> dict[str, bool]:
        try:
            claims = id_token.verify_oauth2_token(body.credential, GoogleRequest(), config.google_client_id)
        except (ValueError, GoogleAuthError) as error:
            raise HTTPException(403, "Google sign-in did not work. Try again.") from error
        email = str(claims.get("email", "")).lower()
        if not claims.get("email_verified") or email not in config.allowed_emails:
            raise HTTPException(403, f"{email or 'This account'} does not have access to Law Clerk.")
        request.session.clear()
        request.session.update(user=claims["sub"], email=email)
        return {"ok": True}

    @app.post("/api/sign-out")
    def sign_out(request: Request) -> dict[str, bool]:
        request.session.clear()
        return {"ok": True}

    # --- Keys ---------------------------------------------------------------------------

    def key_for(user: str, service: str) -> str:
        sealed = store.get_user(user).get("keys", {}).get(service)
        if not sealed:
            return ""
        try:
            return vault.decrypt(sealed.encode()).decode()
        except InvalidToken:
            return ""

    def courtlistener_for(user: str) -> CourtListener:
        token = key_for(user, "courtlistener")
        if not token:
            raise CourtListenerAccessError("Your CourtListener token is missing.")
        return CourtListener(token)

    def model_key_for(user: str, provider: str) -> str:
        key = key_for(user, provider)
        if not key:
            raise ModelAccessError(f"Your {PROVIDERS[provider]} key is missing.")
        return key

    @app.get("/settings")
    def settings(request: Request, user: User, books: Books) -> Response:
        saved = store.get_user(user).get("keys", {})
        return shell(request, "settings.html", books, saved=set(saved))

    @app.put("/api/keys")
    def save_key(body: KeyUpdate, user: User) -> dict[str, Any]:
        if body.service not in KEY_NAMES:
            raise HTTPException(400, "Unknown service.")
        value = body.key.strip()
        if len(value) > 500 or not value.isprintable() or not value.isascii():
            raise HTTPException(400, "That does not look like a key.")
        if " " in value:
            raise HTTPException(400, "There is a space in that key, so it was not saved. Copy only the key itself.")
        keys = dict(store.get_user(user).get("keys", {}))
        if value:
            keys[body.service] = vault.encrypt(value.encode()).decode()
        else:
            keys.pop(body.service, None)
        store.save_user(user, {"keys": keys})
        if not value:
            return {"saved": False}
        # The key is kept whatever the test says: a new key can take a moment to start working.
        try:
            if body.service == "courtlistener":
                CourtListener(value).test_token()
            else:
                test_key(body.service, value)
        except (CourtListenerAccessError, ModelAccessError) as error:
            return {"saved": True, "test": "refused", "message": str(error)}
        except (CourtListenerError, ModelError) as error:
            return {"saved": True, "test": "unknown", "message": str(error)}
        return {"saved": True, "test": "accepted", "message": ""}

    # --- Checks -------------------------------------------------------------------------

    def outdated(check: Record) -> bool:
        if "rules" not in check:
            # Reports did not record this at first. Those made under the first numbered rules note each signal.
            uses = [use for record in store.authorities(check["id"]) for use in record["uses"]]
            check["rules"] = 1 if any("signal" in use for use in uses) else 0
            store.update_check(check["id"], {"rules": check["rules"]})
        return bool(check["rules"] < RULES)

    def listed(checks: list[Record]) -> list[Record]:
        return [check | {"outdated": outdated(check)} for check in checks]

    def latest_checks(user: str, documents: list[Record]) -> dict[str, Record]:
        """The newest check of each document, by the document's id."""
        wanted = {document["id"] for document in documents}
        newest: dict[str, Record] = {}
        for check in store.list_checks(user):  # newest first
            if check.get("document") in wanted:
                newest.setdefault(check["document"], check)
        return {document: check | {"outdated": outdated(check)} for document, check in newest.items()}

    def choices(user: str) -> Record:
        """What a page needs to offer the AI models."""
        profile = store.get_user(user)
        return {
            "by_id": BY_ID,
            "models": MODELS,
            "providers": PROVIDERS,
            "saved": set(profile.get("keys", {})),
            "chosen": profile.get("model", ""),
        }

    def placed(books: Library, place: str) -> tuple[str, str]:
        """The matter and task that a place names. See Placement."""
        matter, _, task = place.partition("/")
        if matter == "new":
            return books.add_matter(books.add_client()["id"])["id"], ""
        if matter:
            find(books, "matters", matter)
        if task and find(books, "tasks", task)["matter"] != matter:
            raise HTTPException(400, "That task is in a different matter.")
        return matter, task

    def keep(books: Library, place: str, file: UploadFile) -> Record:
        filename, data = read_upload(file)
        try:
            read_document(filename, data)
        except DocumentError as error:
            raise HTTPException(422, str(error)) from error
        matter, task = placed(books, place)
        return {"id": books.add_document(matter, filename, data, task)["id"]}

    def usable_model(user: str, model: str) -> None:
        if model not in BY_ID:
            raise HTTPException(400, "Choose a model from the list.")
        if not key_for(user, BY_ID[model].provider):
            raise HTTPException(400, f"Add your {PROVIDERS[BY_ID[model].provider]} key in Settings first.")

    NO_AI = "This matter is set to no AI, so nothing was sent."

    def allow_ai(books: Library, document: Record) -> None:
        if not books.ai_allowed_for(document):
            shared = document.get("also") or document.get("no_ai")
            raise HTTPException(
                400, "This document is also from a matter set to no AI, so nothing was sent." if shared else NO_AI
            )

    def read_upload(file: UploadFile) -> tuple[str, bytes]:
        data = file.file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "This file is larger than 25 MB.")
        name = "".join(c for c in file.filename or "" if c.isprintable()).replace("\\", "/").split("/")[-1]
        # Keep the end, because the ending says what kind of file it is.
        return name[-200:] or "Document", data

    def citations_in(filename: str, data: bytes) -> Extraction:
        try:
            found = extract(read_document(filename, data))
        except DocumentError as error:
            raise HTTPException(422, str(error)) from error
        if not found.authorities:
            raise HTTPException(422, "No citations were found in this document.")
        return found

    def begin(user: str, document: Record, found: Extraction, model: str) -> str:
        check_id = secrets.token_urlsafe(12)
        check = {
            "owner": user,
            "document": document["id"],
            "title": document["title"],
            "model": model,
            "status": "running",
            "message": "",
            "rules": RULES,
            "created": datetime.now(UTC).isoformat(),
            "count": len(found.authorities),
            "loose_quotes": found.loose_quotes[:200],
            "unresolved": found.unresolved[:200],
        }
        store.create_check(check_id, check, new_records(found))
        return check_id

    @app.get("/check")
    def check_page(request: Request, user: User, books: Books, matter: str = "") -> Response:
        return shell(request, "new_check.html", books, place=matter, **choices(user))

    @app.post("/api/checks")
    def create_check(
        user: User,
        books: Books,
        file: Annotated[UploadFile, File()],
        model: Annotated[str, Form()] = "",
        matter: Annotated[str, Form()] = "",
    ) -> Record:
        """Save a brief and start checking it. For what the matter can be, see Placement."""
        place = matter
        if place != "new":
            matter, _ = placed(books, place)
        allowed = matter == "new" or books.ai_allowed(matter)
        if model:
            usable_model(user, model)
            if not allowed:
                raise HTTPException(400, NO_AI)
        filename, data = read_upload(file)
        found = citations_in(filename, data)  # before anything is saved, in case the file is no use
        matter, task = placed(books, place)
        document = books.add_document(matter, filename, data, task)
        check_id = begin(user, document, found, model)
        if allowed:
            store.save_user(user, {"model": model})
        fill = bool(model and matter and books.unfilled(find(books, "matters", matter)))
        return {"id": check_id, "document": document["id"], "matter": matter, "fill": fill}

    @app.post("/api/documents/{document_id}/checks")
    def check_document(body: ModelChoice, document: OwnedDocument, user: User, books: Books) -> Record:
        if body.model:
            usable_model(user, body.model)
            allow_ai(books, document)
        check_id = begin(user, document, citations_in(document["title"], contents(document)), body.model)
        if books.ai_allowed_for(document):
            store.save_user(user, {"model": body.model})
        return {"id": check_id}

    @app.get("/checks/{check_id}")
    def show_check(request: Request, check: Owned, books: Books) -> Response:
        model = BY_ID.get(check["model"])
        document = books.get("documents", check.get("document") or "-")
        return shell(
            request,
            "check.html",
            books,
            check=check,
            model=model.label if model else "",
            outdated=outdated(check),
            document=document,
        )

    @app.get("/api/checks/{check_id}")
    def read_check(check: Owned) -> Record:
        return report(check)

    def report(check: Record) -> Record:
        public = {k: check.get(k) for k in ("id", "title", "status", "message", "until", "unresolved", "loose_quotes")}
        return public | {"authorities": [assess(record) for record in store.authorities(check["id"])]}

    @app.post("/api/checks/{check_id}/step")
    def step(check: Owned, user: User) -> Record:
        if check["status"] == "done":
            return report(check)
        # The setting may have changed, or the document moved, since the check began.
        document = store.get_item("documents", check["document"]) if check.get("document") else None
        if check["model"] and document and not Library(store, user).ai_allowed_for(document):
            text = "This matter is now set to no AI, so this check stopped. Start a new one without AI review."
            store.update_check(check["id"], {"status": "paused", "message": text})
            return report(check | {"status": "paused", "message": text})
        if not store.lease(check["id"], LEASE_SECONDS):
            return report(check) | {"busy": True}
        try:
            Checker(
                store, check, lambda: courtlistener_for(user), lambda provider: model_key_for(user, provider)
            ).step()
        finally:
            store.release(check["id"])
        latest = store.get_check(check["id"])
        if latest is None:  # deleted in another tab during this step
            store.delete_check(check["id"])
            raise HTTPException(404, "This check was deleted.")
        return report(latest)

    @app.delete("/api/checks/{check_id}")
    def delete_check(check: Owned) -> dict[str, bool]:
        store.delete_check(check["id"])
        return {"ok": True}

    # --- Legal questions ----------------------------------------------------------------

    def threads(questions: list[Record]) -> list[Record]:
        """The first question of each thread, with the number of follow-ups. The latest thread comes first."""
        found: dict[str, Record] = {}
        for question in questions:  # oldest first
            if question["thread"] in found:
                found[question["thread"]]["more"] += 1
            elif question["thread"] == question["id"]:
                found[question["id"]] = question | {"more": 0}
        return list(reversed(found.values()))

    @app.get("/ask")
    def ask_page(request: Request, user: User, books: Books, matter: str = "") -> Response:
        chosen = find(books, "matters", matter) if matter else None
        names = {m["id"]: m["name"] for m in books.matters()}
        return shell(
            request,
            "ask.html",
            books,
            matter=chosen,
            place=matter,
            threads=threads(books.questions()),
            matter_names=names,
            requests=MAX_SEARCHES + MAX_READS,
            **choices(user),
        )

    @app.post("/api/questions")
    def add_question(body: NewQuestion, user: User, books: Books) -> Record:
        earlier: list[Record] = []
        matter = body.matter
        if body.thread:
            matter = find(books, "questions", body.thread)["matter"]
            earlier = books.questions(thread=body.thread)
            if any(question["status"] != "done" for question in earlier):
                raise HTTPException(400, "Wait for the last answer before you ask a follow-up.")
        elif matter:
            find(books, "matters", matter)
        if not books.ai_allowed(matter):
            raise HTTPException(400, "This matter is set to no AI, so nothing was sent.")
        usable_model(user, body.model)
        if body.research and not key_for(user, "courtlistener"):
            raise HTTPException(400, "Add your CourtListener token in Settings first, or ask without CourtListener.")
        question = books.add_question(new_question(body.text, body.model, body.research, matter, earlier), body.thread)
        store.save_user(user, {"model": body.model})
        return {"id": question["id"], "thread": question["thread"]}

    def answered(question: Record) -> Record:
        """What the page shows. The sources are the cases that were read."""
        model = BY_ID.get(question["model"])
        fields = ("id", "text", "research", "status", "message", "until", "log", "sources", "answer", "created")
        return {k: question.get(k) for k in fields} | {"model": model.label if model else question["model"]}

    @app.get("/questions/{question_id}")
    def show_question(request: Request, question: OwnedQuestion, user: User, books: Books) -> Response:
        if question["thread"] != question["id"]:
            return RedirectResponse(f"/questions/{question['thread']}", 303)
        matter = books.get("matters", question["matter"]) if question["matter"] else None
        return shell(
            request,
            "question.html",
            books,
            matter=matter,
            question=question,
            ai=books.ai_allowed(question["matter"]),
            last=books.questions(thread=question["id"])[-1],
            **choices(user),
        )

    @app.get("/api/questions/{question_id}")
    def read_question(question: OwnedQuestion, books: Books) -> list[Record]:
        return [answered(q) for q in books.questions(thread=question["thread"])]

    @app.post("/api/questions/{question_id}/step")
    def step_question(body: QuestionStep, question: OwnedQuestion, user: User, books: Books) -> Record:
        if question["status"] == "done":
            return answered(question)
        # The setting may have changed since the question was asked.
        if not books.ai_allowed(question["matter"]):
            text = "This matter is now set to no AI, so this question stopped."
            store.update_item("questions", question["id"], {"status": "paused", "message": text})
            return answered(question | {"status": "paused", "message": text})
        if not store.lease(question["id"], LEASE_SECONDS, "questions"):
            return answered(question) | {"busy": True}
        try:
            question = find(books, "questions", question["id"])  # another tab may have just moved it along
            if question["status"] != "done":
                if body.finish:
                    question |= {"todo": [], "enough": True}
                earlier = [q for q in books.questions(thread=question["thread"]) if q["created"] < question["created"]]
                matter = books.get("matters", question["matter"]) if question["matter"] else None
                Researcher(
                    store,
                    question,
                    earlier,
                    matter,
                    lambda: courtlistener_for(user),
                    lambda provider: model_key_for(user, provider),
                ).step()
        finally:
            store.release(question["id"], "questions")
        return answered(find(books, "questions", question["id"]))

    @app.delete("/api/questions/{question_id}")
    def delete_question(question: OwnedQuestion, books: Books) -> dict[str, bool]:
        """Delete a question with its follow-ups."""
        books.delete_questions(books.questions(thread=question["thread"]))
        return {"ok": True}

    # --- Clients, matters and documents -------------------------------------------------

    def contents(document: Record) -> bytes:
        data = store.get_file(document["id"])
        if data is None:
            raise HTTPException(404, "The file for this document is missing. Upload it again.")
        return data

    @app.get("/")
    def home(request: Request, user: User, books: Books) -> Response:
        documents = books.documents()
        counts: dict[str, int] = {}
        for document in documents:
            for matter in {matter for matter, _ in places_of(document)}:
                counts[matter] = counts.get(matter, 0) + 1
        unfiled = [document for document in documents if not document["matter"]]
        return shell(
            request,
            "home.html",
            books,
            counts=counts,
            areas=AREAS,
            unfiled=unfiled,
            latest=latest_checks(user, unfiled),
            # Made before documents were kept, so there is no document to list them under.
            loose=listed([check for check in store.list_checks(user) if not check.get("document")]),
            by_id=BY_ID,
        )

    @app.post("/api/clients")
    def add_client(body: Named, books: Books) -> Record:
        """A new client comes with a first matter, ready for a document."""
        client = books.add_client(body.name)
        return {"id": client["id"], "matter": books.add_matter(client["id"])["id"]}

    @app.get("/clients/{client_id}")
    def show_client(request: Request, client: OwnedClient, books: Books) -> Response:
        matters = books.matters(client["id"])
        inside = {matter["id"]: {d["id"] for d in books.documents(matter["id"])} for matter in matters}
        counts = {matter: len(found) for matter, found in inside.items()}
        total = len(set().union(*inside.values()))
        return shell(
            request, "client.html", books, client=client, matters=matters, counts=counts, total=total, areas=AREAS
        )

    @app.put("/api/clients/{client_id}")
    def rename_client(body: Named, client: OwnedClient, books: Books) -> dict[str, bool]:
        books.rename_client(client, body.name)
        return {"ok": True}

    @app.delete("/api/clients/{client_id}")
    def delete_client(client: OwnedClient, books: Books) -> dict[str, bool]:
        books.delete_client(client)
        return {"ok": True}

    @app.post("/api/clients/{client_id}/matters")
    def add_matter(body: Named, client: OwnedClient, books: Books) -> Record:
        return {"matter": books.add_matter(client["id"], body.name)["id"]}

    @app.get("/matters/{matter_id}")
    def show_matter(
        request: Request, matter: OwnedMatter, user: User, books: Books, task: str | None = None
    ) -> Response:
        names = {t["id"]: t["name"] for t in books.tasks(matter["id"])}
        documents = []
        only_here = 0
        for document in books.documents(matter["id"]):
            here = [p for p in places_of(document) if p[0] == matter["id"]]
            only_here += len(here) == len(places_of(document))
            documents.append(at(document, here[0]) | {"label": ", ".join(names[t] for _, t in here if t in names)})
        return shell(
            request,
            "matter.html",
            books,
            matter=matter,
            task="" if task == "none" else task,
            clients=books.clients(),
            documents=documents,
            only_here=only_here,
            latest=latest_checks(user, documents),
            areas=AREAS,
            unfilled=books.unfilled(matter),
            threads=threads(books.questions(matter["id"])),
            **choices(user),
        )

    @app.put("/api/matters/{matter_id}")
    def change_matter(body: MatterUpdate, matter: OwnedMatter, books: Books) -> dict[str, bool]:
        find(books, "clients", body.client)
        books.change_matter(matter, body.model_dump())
        return {"ok": True}

    @app.delete("/api/matters/{matter_id}")
    def delete_matter(matter: OwnedMatter, books: Books) -> dict[str, bool]:
        books.delete_matter(matter)
        return {"ok": True}

    @app.post("/api/matters/{matter_id}/documents")
    def add_document(
        matter: OwnedMatter, books: Books, file: Annotated[UploadFile, File()], task: Annotated[str, Form()] = ""
    ) -> Record:
        return keep(books, f"{matter['id']}/{task}", file)

    @app.post("/api/documents")
    def add_document_anywhere(
        books: Books, file: Annotated[UploadFile, File()], place: Annotated[str, Form()] = ""
    ) -> Record:
        return keep(books, place, file)

    # --- Tasks --------------------------------------------------------------------------

    @app.post("/api/matters/{matter_id}/tasks")
    def add_task(body: Named, matter: OwnedMatter, books: Books) -> Record:
        return {"task": books.add_task(matter["id"], body.name)["id"]}

    @app.get("/tasks/{task_id}")
    def show_task(request: Request, task: OwnedTask, user: User, books: Books) -> Response:
        here = (task["matter"], task["id"])
        documents = [at(d, here) for d in books.documents(task["matter"]) if here in places_of(d)]
        return shell(
            request,
            "task.html",
            books,
            matter=find(books, "matters", task["matter"]),
            task=task["id"],
            documents=documents,
            latest=latest_checks(user, documents),
        )

    @app.put("/api/tasks/{task_id}")
    def rename_task(body: Named, task: OwnedTask, books: Books) -> dict[str, bool]:
        books.rename_task(task, body.name)
        return {"ok": True}

    @app.delete("/api/tasks/{task_id}")
    def delete_task(task: OwnedTask, books: Books) -> dict[str, bool]:
        books.delete_task(task)
        return {"ok": True}

    # --- Choosing from the menu ----------------------------------------------------------

    # Each opens the newest document in what was chosen, or its own page when it has none.

    def opened(document: Record, place: Place) -> Response:
        return RedirectResponse(f"/documents/{document['id']}{at(document, place)['query']}", 303)

    @app.get("/open/clients/{client_id}")
    def open_client(client: OwnedClient, books: Books) -> Response:
        matters = [matter["id"] for matter in books.matters(client["id"])]
        for document in books.documents():
            for place in places_of(document):
                if place[0] in matters:
                    return opened(document, place)
        return RedirectResponse(f"/matters/{matters[0]}" if matters else f"/clients/{client['id']}", 303)

    @app.get("/open/matters/{matter_id}")
    def open_matter(matter: OwnedMatter, books: Books, task: str = "") -> Response:
        """With task=none, only the documents that have no task."""
        known = {t["id"] for t in books.tasks(matter["id"])}
        for document in books.documents(matter["id"]):
            for place in places_of(document):
                if place[0] == matter["id"] and (task != "none" or place[1] not in known):
                    return opened(document, place)
        return RedirectResponse(f"/matters/{matter['id']}{'?task=none' if task == 'none' else ''}", 303)

    @app.get("/open/tasks/{task_id}")
    def open_task(task: OwnedTask, books: Books) -> Response:
        here = (task["matter"], task["id"])
        newest = next((d for d in books.documents(task["matter"]) if here in places_of(d)), None)
        return opened(newest, here) if newest else RedirectResponse(f"/tasks/{task['id']}", 303)

    @app.get("/unfiled")
    def open_unfiled(request: Request, books: Books) -> Response:
        newest = next((d for d in books.documents() if not d["matter"]), None)
        if newest:
            return RedirectResponse(f"/documents/{newest['id']}", 303)
        return shell(request, "unfiled.html", books, show_unfiled=True)

    @app.post("/api/matters/{matter_id}/fill")
    def fill_matter(body: FillRequest, matter: OwnedMatter, user: User, books: Books) -> Record:
        """Have an AI model read a document in the matter and fill in whatever is still blank."""
        document = find(books, "documents", body.document)
        if matter["id"] not in {m for m, _ in places_of(document)}:
            raise HTTPException(400, "That document is in a different matter.")
        usable_model(user, body.model)
        allow_ai(books, document)
        model = BY_ID[body.model]
        try:
            streams = read_document(document["title"], contents(document))
            details = read_details(model, model_key_for(user, model.provider), streams)
        except DocumentError as error:
            raise HTTPException(422, str(error)) from error
        except ModelError as error:
            # Kept on the matter too, because the page that asked may already be showing something else.
            store.update_item("matters", matter["id"], {"note": f"The details were not filled in. {error}"})
            raise HTTPException(502, str(error)) from error
        books.fill(matter["id"], details, document["title"])
        return {"ok": True}

    @app.get("/documents/{document_id}")
    def show_document(request: Request, document: OwnedDocument, user: User, books: Books) -> Response:
        ai = books.ai_allowed_for(document)
        inside = request.query_params.get("in", "").split("/")[0]
        matters = [m for m, _ in places_of(document)]
        matter = books.get("matters", inside if inside in matters else matters[0] or "-")
        return shell(
            request,
            "document.html",
            books,
            document=document,
            checks=listed(books.checks(document["id"])),
            ai=ai,
            unfilled=bool(matter and ai and books.unfilled(matter)),
            **choices(user),
        )

    @app.get("/documents/{document_id}/file")
    def download(document: OwnedDocument) -> Response:
        # Always a download, so that an uploaded file can never run as a page of this site.
        header = f"attachment; filename*=utf-8''{quote(document['title'], safe='')}"
        return Response(contents(document), 200, {"Content-Disposition": header}, "application/octet-stream")

    @app.get("/documents/{document_id}/thumbnail")
    def thumbnail(document: OwnedDocument, books: Books) -> Response:
        """A picture of the first page, made the first time it is asked for. An empty file means none could be made."""
        name = f"{document['id']}.png"
        picture = store.get_file(name)
        if picture is None:
            picture = first_page(document["title"], contents(document))
            store.save_file(name, picture)
            if books.get("documents", document["id"]) is None:  # deleted in the meantime
                store.delete_file(name)
        if not picture:
            return RedirectResponse("/static/page.svg", 303)
        return Response(picture, media_type="image/png")

    @app.put("/api/documents/{document_id}")
    def move_document(body: Move, document: OwnedDocument, books: Books) -> Record:
        places = places_of(document)
        source = next((p for p in places if written(p) == body.source), None) if body.source else places[0]
        if source is None:
            raise HTTPException(409, "This document is no longer there. Reload the page.")
        if not body.matter and len(places) > 1:
            raise HTTPException(400, "This document is in other places too. Remove it from this one instead.")
        target = placed(books, body.matter)
        books.move(document, source, target)
        return {"matter": target[0], "place": written(target)}

    @app.post("/api/documents/{document_id}/places")
    def reuse_document(body: Placement, document: OwnedDocument, books: Books) -> Record:
        """Put a document in one more place. It is the same document there, with the same reports."""
        if body.matter in ("", "new"):
            raise HTTPException(400, "Choose a matter first.")
        place = placed(books, body.matter)
        books.set_places(document, [*places_of(document), place])
        return {"place": written(place)}

    @app.delete("/api/documents/{document_id}/places")
    def remove_from_place(place: str, document: OwnedDocument, books: Books) -> dict[str, bool]:
        if not books.leave(document, [p for p in places_of(document) if written(p) == place]):
            raise HTTPException(400, "This is the only place this document is in.")
        return {"ok": True}

    @app.delete("/api/documents/{document_id}")
    def delete_document(document: OwnedDocument, books: Books) -> dict[str, bool]:
        books.delete_document(document)
        return {"ok": True}

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    return app
