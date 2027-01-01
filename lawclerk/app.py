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
from .library import Library
from .models import BY_ID, MODELS, PROVIDERS, ModelAccessError, ModelError, test_key
from .store import CloudStore, Record, SqliteStore, Store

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
    matter: str


class ModelChoice(BaseModel):
    model: str


class FillRequest(ModelChoice):
    document: str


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

    def owned_document(document_id: str, books: Books) -> Record:
        return find(books, "documents", document_id)

    OwnedClient = Annotated[Record, Depends(owned_client)]
    OwnedMatter = Annotated[Record, Depends(owned_matter)]
    OwnedDocument = Annotated[Record, Depends(owned_document)]

    @app.exception_handler(HTTPException)
    async def on_error(request: Request, error: HTTPException) -> Response:
        if error.status_code == 401 and not request.url.path.startswith("/api/"):
            return RedirectResponse("/sign-in", 303)
        return JSONResponse({"detail": error.detail}, error.status_code)

    def page(request: Request, name: str, **context: Any) -> HTMLResponse:
        email = "" if config.local else request.session.get("email", "")
        return templates.TemplateResponse(request, name, {"email": email, "local": config.local, **context})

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
    def settings(request: Request, user: User) -> Response:
        saved = store.get_user(user).get("keys", {})
        return page(request, "settings.html", saved=set(saved))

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

    def places(books: Library) -> list[tuple[Record, list[Record]]]:
        """Every client with its matters, for a list to choose from."""
        matters = books.matters()
        return [(client, [m for m in matters if m["client"] == client["id"]]) for client in books.clients()]

    def usable_model(user: str, model: str) -> None:
        if model not in BY_ID:
            raise HTTPException(400, "Choose a model from the list.")
        if not key_for(user, BY_ID[model].provider):
            raise HTTPException(400, f"Add your {PROVIDERS[BY_ID[model].provider]} key in Settings first.")

    def allow_ai(books: Library, matter_id: str) -> None:
        if not books.ai_allowed(matter_id):
            raise HTTPException(400, "This matter is set to no AI, so nothing was sent.")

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
        return page(request, "new_check.html", places=places(books), place=matter, **choices(user))

    @app.post("/api/checks")
    def create_check(
        user: User,
        books: Books,
        file: Annotated[UploadFile, File()],
        model: Annotated[str, Form()] = "",
        matter: Annotated[str, Form()] = "",
    ) -> Record:
        """Save a brief and start checking it. The matter is an id, "new", or empty for unfiled."""
        if matter not in ("", "new"):
            find(books, "matters", matter)
        allowed = matter == "new" or books.ai_allowed(matter)
        if model:
            usable_model(user, model)
            if not allowed:
                allow_ai(books, matter)
        filename, data = read_upload(file)
        found = citations_in(filename, data)  # before anything is saved, in case the file is no use
        if matter == "new":
            matter = books.add_matter(books.add_client()["id"])["id"]
        document = books.add_document(matter, filename, data)
        check_id = begin(user, document, found, model)
        if allowed:
            store.save_user(user, {"model": model})
        fill = bool(model and matter and books.unfilled(find(books, "matters", matter)))
        return {"id": check_id, "document": document["id"], "matter": matter, "fill": fill}

    @app.post("/api/documents/{document_id}/checks")
    def check_document(body: ModelChoice, document: OwnedDocument, user: User, books: Books) -> Record:
        if body.model:
            usable_model(user, body.model)
            allow_ai(books, document["matter"])
        check_id = begin(user, document, citations_in(document["title"], contents(document)), body.model)
        if books.ai_allowed(document["matter"]):
            store.save_user(user, {"model": body.model})
        return {"id": check_id}

    @app.get("/checks/{check_id}")
    def show_check(request: Request, check: Owned, books: Books) -> Response:
        model = BY_ID.get(check["model"])
        document = books.get("documents", check.get("document") or "-")
        return page(
            request,
            "check.html",
            check=check,
            model=model.label if model else "",
            outdated=outdated(check),
            document=document,
            **above(books, document),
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
        if check["model"] and document and not Library(store, user).ai_allowed(document["matter"]):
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

    # --- Clients, matters and documents -------------------------------------------------

    def contents(document: Record) -> bytes:
        data = store.get_file(document["id"])
        if data is None:
            raise HTTPException(404, "The file for this document is missing. Upload it again.")
        return data

    def above(books: Library, document: Record | None) -> Record:
        """The matter and client a document is in, for the line at the top of a page."""
        matter = books.get("matters", document["matter"]) if document and document["matter"] else None
        return {"matter": matter, "client": books.get("clients", matter["client"]) if matter else None}

    @app.get("/")
    def home(request: Request, user: User, books: Books) -> Response:
        documents = books.documents()
        counts: dict[str, int] = {}
        for document in documents:
            counts[document["matter"]] = counts.get(document["matter"], 0) + 1
        unfiled = [document for document in documents if not document["matter"]]
        return page(
            request,
            "home.html",
            places=places(books),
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
        counts = {matter["id"]: len(books.documents(matter["id"])) for matter in matters}
        return page(request, "client.html", client=client, matters=matters, counts=counts, areas=AREAS)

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
    def show_matter(request: Request, matter: OwnedMatter, user: User, books: Books) -> Response:
        documents = books.documents(matter["id"])
        return page(
            request,
            "matter.html",
            matter=matter,
            client=books.get("clients", matter["client"]),
            clients=books.clients(),
            documents=documents,
            latest=latest_checks(user, documents),
            areas=AREAS,
            unfilled=books.unfilled(matter),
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
    def add_document(matter: OwnedMatter, books: Books, file: Annotated[UploadFile, File()]) -> Record:
        filename, data = read_upload(file)
        try:
            read_document(filename, data)
        except DocumentError as error:
            raise HTTPException(422, str(error)) from error
        return {"id": books.add_document(matter["id"], filename, data)["id"]}

    @app.post("/api/matters/{matter_id}/fill")
    def fill_matter(body: FillRequest, matter: OwnedMatter, user: User, books: Books) -> Record:
        """Have an AI model read a document in the matter and fill in whatever is still blank."""
        document = find(books, "documents", body.document)
        if document["matter"] != matter["id"]:
            raise HTTPException(400, "That document is in a different matter.")
        usable_model(user, body.model)
        allow_ai(books, matter["id"])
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
        return page(
            request,
            "document.html",
            document=document,
            checks=listed(books.checks(document["id"])),
            places=places(books),
            place=document["matter"],
            ai=books.ai_allowed(document["matter"]),
            **above(books, document),
            **choices(user),
        )

    @app.get("/documents/{document_id}/file")
    def download(document: OwnedDocument) -> Response:
        # Always a download, so that an uploaded file can never run as a page of this site.
        header = f"attachment; filename*=utf-8''{quote(document['title'], safe='')}"
        return Response(contents(document), 200, {"Content-Disposition": header}, "application/octet-stream")

    @app.put("/api/documents/{document_id}")
    def move_document(body: Placement, document: OwnedDocument, books: Books) -> Record:
        matter = body.matter
        if matter == "new":
            matter = books.add_matter(books.add_client()["id"])["id"]
        elif matter:
            find(books, "matters", matter)
        store.update_item("documents", document["id"], {"matter": matter})
        return {"matter": matter}

    @app.delete("/api/documents/{document_id}")
    def delete_document(document: OwnedDocument, books: Books) -> dict[str, bool]:
        books.delete_document(document)
        return {"ok": True}

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    return app
