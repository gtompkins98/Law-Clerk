"""The AI models that can judge whether a case supports what the brief says about it.

Add a model by adding a line to MODELS. Each provider has one function that sends a system
prompt and a user prompt, and returns an object of the requested Pydantic type.
"""

from __future__ import annotations

from dataclasses import dataclass

import anthropic
import httpx
import openai
from google import genai
from google.genai import _interactions as gemini  # the errors have no public home yet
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
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as error:
        raise ModelAccessError("Anthropic did not accept your API key.") from error
    except anthropic.RateLimitError as error:
        raise ModelError("Anthropic is limiting requests on your account. Try again shortly.") from error
    except anthropic.BadRequestError as error:
        if "credit balance" in error.message:
            raise ModelAccessError("Your Anthropic account is out of credit.") from error
        raise ModelError(f"Anthropic refused the request: {error.message}") from error
    except anthropic.APIError as error:
        raise ModelError("Anthropic could not be reached or had a problem.") from error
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
    except (openai.AuthenticationError, openai.PermissionDeniedError) as error:
        raise ModelAccessError("OpenAI did not accept your API key.") from error
    except openai.RateLimitError as error:
        if error.code == "insufficient_quota":
            raise ModelAccessError("Your OpenAI account is out of credit.") from error
        raise ModelError("OpenAI is limiting requests on your account. Try again shortly.") from error
    except openai.APIError as error:
        raise ModelError(f"OpenAI could not answer: {error.message}") from error
    if response.output_parsed is None:
        raise ModelError(f"{model.label} did not finish its answer.")
    return response.output_parsed


def _google[T: BaseModel](model: Model, key: str, system: str, prompt: str, shape: type[T]) -> T:
    client = genai.Client(api_key=key)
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
        if error.status_code in (401, 403) or "API key" in str(error):
            raise ModelAccessError("Google did not accept your API key.") from error
        if error.status_code == 429:
            raise ModelError("Google is limiting requests on your account. Try again shortly.") from error
        raise ModelError("Google could not answer this request.") from error
    except httpx.HTTPError as error:
        raise ModelError("Google could not be reached.") from error
    if isinstance(response, gemini.Stream) or not response.output_text:
        raise ModelError(f"{model.label} did not finish its answer.")
    return shape.model_validate_json(response.output_text)
