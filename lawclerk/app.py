"""The web application."""

# Annotations are left as they are here: FastAPI has to see the types defined inside create_app.
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from .checker import LEASE_SECONDS, RULES, Checker, assess, new_records
from .citations import extract
from .config import Config, from_environment
from .courtlistener import CourtListener, CourtListenerAccessError, CourtListenerError
from .documents import DocumentError, read_document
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

    @app.get("/")
    def home(request: Request, user: User) -> Response:
        profile = store.get_user(user)
        saved = set(profile.get("keys", {}))
        return page(
            request,
            "home.html",
            checks=[check | {"outdated": outdated(check)} for check in store.list_checks(user)],
            by_id=BY_ID,
            models=MODELS,
            providers=PROVIDERS,
            saved=saved,
            chosen=profile.get("model", ""),
        )

    @app.post("/api/checks")
    def create_check(user: User, file: Annotated[UploadFile, File()], model: Annotated[str, Form()] = "") -> Record:
        if model and model not in BY_ID:
            raise HTTPException(400, "Choose a model from the list.")
        if model and not key_for(user, BY_ID[model].provider):
            raise HTTPException(400, f"Add your {PROVIDERS[BY_ID[model].provider]} key in Settings first.")
        data = file.file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "This file is larger than 25 MB.")
        try:
            found = extract(read_document(file.filename or "", data))
        except DocumentError as error:
            raise HTTPException(422, str(error)) from error
        if not found.authorities:
            raise HTTPException(422, "No citations were found in this document.")
        check_id = secrets.token_urlsafe(12)
        # The brief itself is not kept, only its citations and the sentences around them.
        check = {
            "owner": user,
            "title": (file.filename or "Brief")[:200],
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
        store.save_user(user, {"model": model})
        return {"id": check_id}

    @app.get("/checks/{check_id}")
    def show_check(request: Request, check: Owned) -> Response:
        model = BY_ID.get(check["model"])
        return page(request, "check.html", check=check, model=model.label if model else "", outdated=outdated(check))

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

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    return app
