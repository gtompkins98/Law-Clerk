"""The AI models that can judge whether a case supports what the brief says about it.

Add a model by adding a line to MODELS. Each provider has one function that sends a system
prompt and a user prompt, and returns an object of the requested Pydantic type.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import anthropic
import httpx
import httpx2
import openai
from google import genai
from google.genai import _interactions as gemini  # the errors have no public home yet
from google.genai import errors as google_errors
from google.genai import types as google_types
from pydantic import BaseModel, ValidationError


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    provider: str
    note: str


PROVIDERS = {"anthropic": "Anthropic", "openai": "OpenAI", "google": "Google"}

MODELS = [
    Model("claude-opus-5-6", "Claude Opus 5.6", "anthropic", "Careful reading"),
    Model("claude-sonnet-5-6", "Claude Sonnet 5.6", "anthropic", "About half the cost of Opus"),
    Model("claude-haiku-5-5", "Claude Haiku 5.5", "anthropic", "Fastest and cheapest Claude"),
    Model("gpt-6.3-astra", "GPT-6.3 Astra", "openai", "OpenAI's flagship"),
    Model("gpt-6.2-sol", "GPT-6.2 Sol", "openai", "Balances quality and cost"),
    Model("gemini-4-argon", "Gemini 4 Argon", "google", "Google's flagship"),
    Model("gemini-3.8-flash", "Gemini 3.8 Flash", "google", "Fast"),
]
BY_ID = {model.id: model for model in MODELS}

TIMEOUT = 600.0
TEST_TIMEOUT = 15.0
MAX_TOKENS = 16000


class ModelError(Exception):
    """One request failed. Trying again later can work."""


class ModelAccessError(ModelError):
    """The key is missing, wrong or out of credit. Every request will fail until it is fixed."""


def ask[T: BaseModel](model: Model, key: str, system: str, prompt: str, shape: type[T]) -> T:
    call = {"anthropic": _anthropic, "openai": _openai, "google": _google}[model.provider]
    try:
        return call(model, key, system, prompt, shape)
    except ValidationError as error:
        raise ModelError(f"{model.label} returned an answer that could not be read.") from error


def test_key(provider: str, key: str) -> None:
    """Ask the provider for its list of models, which is free and sends nothing but the key.

    Raises ModelAccessError if the key is refused and ModelError if the test could not be made.
    A key that passes can still be out of credit.
    """
    if provider == "anthropic":
        try:
            anthropic.Anthropic(api_key=key, timeout=TEST_TIMEOUT, max_retries=0).models.list(limit=1)
        except anthropic.APIError as error:
            raise _anthropic_error(error, key) from error
    elif provider == "openai":
        try:
            openai.OpenAI(api_key=key, timeout=TEST_TIMEOUT, max_retries=0).models.list()
        except openai.APIError as error:
            raise _openai_error(error, key) from error
    else:
        options = google_types.HttpOptions(timeout=int(TEST_TIMEOUT * 1000))
        client = genai.Client(api_key=key, vertexai=False, http_options=options)
        try:
            client.models.list(config={"page_size": 1})
        except google_errors.APIError as error:
            raise _google_error(error.code, error.details, key) from error
        except (httpx.HTTPError, httpx2.HTTPError) as error:
            raise ModelError("Google could not be reached.") from error


def _detail(body: Any) -> dict[str, Any]:
    """The part of an error reply that holds the message. Providers wrap it differently."""
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body = body["error"]
    return body if isinstance(body, dict) else {}


def _said(name: str, body: Any, key: str, code: str = "") -> str:
    """The provider's own reason, with the key and anything that looks like part of one removed."""
    message = str(_detail(body).get("message") or "").replace(key, "[key]")
    message = re.sub(r"(?:\bsk-|\bAIza|\bAQ\.)[^\s'\"]+|[^\s'\"]*\*{2,}[^\s'\"]*", "[key]", message)
    message = " ".join(message.split())[:400].rstrip(".")
    if not message:
        return f"{name} gave no reason{f' ({code})' if code else ''}."
    return f"{name} said: \u201c{message}.\u201d{f' ({code})' if code else ''}"


def _anthropic_error(error: anthropic.APIError, key: str) -> ModelError:
    if not isinstance(error, anthropic.APIStatusError):
        return ModelError("Anthropic could not be reached.")
    said = _said("Anthropic", error.body, key, str(error.status_code))
    if "credit balance" in said:
        return ModelAccessError(f"Your Anthropic account is out of credit. {said}")
    if error.status_code in (401, 403):
        return ModelAccessError(f"Anthropic refused your API key. {said}")
    if error.status_code == 429:
        return ModelError(f"Anthropic is limiting requests on your account. {said}")
    return ModelError(f"Anthropic could not answer. {said}")


def _openai_error(error: openai.APIError, key: str) -> ModelError:
    if not isinstance(error, openai.APIStatusError):
        return ModelError("OpenAI could not be reached.")
    said = _said("OpenAI", error.body, key, str(error.status_code))
    if error.code == "insufficient_quota":
        return ModelAccessError(f"Your OpenAI account is out of credit. {said}")
    if error.status_code in (401, 403):
        return ModelAccessError(f"OpenAI refused your API key. {said}")
    if error.status_code == 429:
        return ModelError(f"OpenAI is limiting requests on your account. {said}")
    return ModelError(f"OpenAI could not answer. {said}")


def _google_error(status: int | None, body: Any, key: str) -> ModelError:
    detail = _detail(body)
    parts = detail.get("details")
    reasons = (
        [str(part["reason"]) for part in parts if isinstance(part, dict) and part.get("reason")]
        if isinstance(parts, list)
        else []
    )
    reason = reasons[0] if reasons else str(detail.get("status") or "")
    said = _said("Google", body, key, " ".join(filter(None, [str(status or ""), reason])))
    if reason in ("API_KEY_INVALID", "ACCESS_TOKEN_TYPE_UNSUPPORTED"):
        return ModelAccessError(
            f"Google did not recognize your API key. {said} If you just created the key, wait a minute and try "
            "again. Otherwise copy the whole key again, or create a new one."
        )
    if status in (401, 403) or reason.startswith("API_KEY") or reason == "FAILED_PRECONDITION":
        return ModelAccessError(f"Google would not let this key use Gemini. {said}")
    if status == 429:
        return ModelError(f"Google is limiting requests on your account. {said}")
    return ModelError(f"Google could not answer. {said}")


def _anthropic[T: BaseModel](model: Model, key: str, system: str, prompt: str, shape: type[T]) -> T:
    client = anthropic.Anthropic(api_key=key, timeout=TIMEOUT)
    messages: list[anthropic.types.beta.BetaMessageParam] = [{"role": "user", "content": prompt}]
    try:
        if model.id == "claude-haiku-5-5":  # has no server-side fallback
            response = client.beta.messages.parse(
                model=model.id,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=messages,
                output_format=shape,
                output_config={"effort": "medium"},
            )
        else:
            response = client.beta.messages.parse(
                model=model.id,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=messages,
                output_format=shape,
                output_config={"effort": "medium"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
    except anthropic.APIError as error:
        raise _anthropic_error(error, key) from error
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise ModelError(f"{model.label} did not finish its answer ({response.stop_reason}).")
    return response.parsed_output


def _openai[T: BaseModel](model: Model, key: str, system: str, prompt: str, shape: type[T]) -> T:
    client = openai.OpenAI(api_key=key, timeout=TIMEOUT)
    try:
        response = client.responses.parse(
            model=model.id,
            instructions=system,
            input=prompt,
            text_format=shape,
            max_output_tokens=MAX_TOKENS,
            store=False,  # do not keep the brief's language on OpenAI's side for later retrieval
        )
    except openai.APIError as error:
        raise _openai_error(error, key) from error
    if response.output_parsed is None:
        raise ModelError(f"{model.label} did not finish its answer.")
    return response.output_parsed


def _google[T: BaseModel](model: Model, key: str, system: str, prompt: str, shape: type[T]) -> T:
    # Say vertexai=False so that Google Cloud settings on this computer cannot redirect the call.
    client = genai.Client(api_key=key, vertexai=False)
    try:
        response = client.interactions.create(
            model=model.id,
            system_instruction=system,
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": shape.model_json_schema(),
            },
            store=False,
            timeout=TIMEOUT,
        )
    except gemini.APIError as error:
        status = getattr(error, "status_code", None)
        if status is None:
            raise ModelError("Google could not be reached.") from error
        raise _google_error(status, error.body, key) from error
    except (httpx.HTTPError, httpx2.HTTPError) as error:
        raise ModelError("Google could not be reached.") from error
    if isinstance(response, gemini.Stream) or not response.output_text:
        raise ModelError(f"{model.label} did not finish its answer.")
    return shape.model_validate_json(response.output_text)
